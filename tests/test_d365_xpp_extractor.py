"""D365 metadata participates in the deterministic code pipeline."""
import json
import os
from pathlib import Path
import subprocess
import sys

from graphify.detect import classify_file, detect
from graphify.extract import collect_files, extract


def _write(root, filename, text, encoding="utf-8"):
    path = root / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.strip() + "\n", encoding=encoding)
    return path


def _method(name, body):
    return f"<Method><Name>{name}</Name><Source>\n<![CDATA[\n{body}]]>\n</Source></Method>"


def _metadata(kind, name, *, methods="", declaration="", extra=""):
    return f"""<{kind}>
<Name>{name}</Name>
<SourceCode><Declaration><![CDATA[{declaration}]]></Declaration><Methods>
{methods}
</Methods></SourceCode>
{extra}
</{kind}>"""


def _edges(graph):
    labels = {node["id"]: node["label"] for node in graph["nodes"]}
    return {
        (labels[edge["source"]], labels[edge["target"]], edge["relation"]): edge
        for edge in graph.get("links", graph.get("edges", []))
    }


def _line(path, text):
    return next(f"L{i}" for i, line in enumerate(path.read_text().splitlines(), 1)
                if text in line)


def test_detect_d365_roots_without_treating_other_xml_as_code(tmp_path):
    table = _write(tmp_path, "AxTable/Line.xMl", _metadata("AxTable", "Line"))
    view = _write(tmp_path, "arbitrary-folder/View.xml",
                  '<?xml version="1.0" encoding="utf-16"?>\n'
                  '<d:AxView xmlns:d="urn:test"><d:Name>View</d:Name></d:AxView>',
                  encoding="utf-16")
    mapping = _write(tmp_path, "AxMap/Mapping.xml", _metadata("AxMap", "Mapping"))
    arbitrary = _write(tmp_path, "AxClass/not-xpp.xml", "<config><AxClass/></config>")
    doctype = _write(tmp_path, "AxClass/entity.xml", "<!DOCTYPE AxClass><AxClass/>")
    build = detect(tmp_path)["files"]
    assert {Path(p).name for p in build["code"]} == {table.name, view.name, mapping.name}
    assert classify_file(arbitrary) is None and classify_file(doctype) is None
    assert set(collect_files(tmp_path)) == {table, view, mapping}
    graph = extract([view, mapping], cache_root=tmp_path, root=tmp_path)
    assert {"view", "map"} <= {n["metadata"]["kind"] for n in graph["nodes"]}


def test_d365_cli_preserves_xml_provenance_and_resolves_only_grounded_edges(tmp_path):
    sales_line = _write(tmp_path, "AxTable/SalesLine.xMl", _metadata(
        "AxTable", "SalesLine",
        methods=_method("update", "public void update()\n{\n}") +
        _method("find", "public static SalesLine find()\n{\n}"),
        extra="<Fields><AxTableField>\n<Name>LineNum</Name>\n</AxTableField></Fields>",
    ))
    _write(tmp_path, "AxTableExtension/SalesLine.Custom.xml", _metadata(
        "AxTableExtension", "SalesLine.Custom",
        extra="<Fields><AxTableField><Name>CustomNum</Name></AxTableField></Fields>",
    ))
    _write(tmp_path, "AxClass/Other.xml", _metadata(
        "AxClass", "Other", methods=_method("update", "public void update() {}"),
    ))
    helper = _write(tmp_path, "AxClass/Helper.xml", _metadata(
        "AxClass", "Helper",
        declaration="public class Helper { SalesLine memberBuffer; }",
        methods=_method("renumber", '''
// Documentation in the same CDATA block as the method.
public void renumber(SalesLine typedParameter)
{
    #LocalMacro
    SalesLine first, salesLine;
    str text = @"unknown.update() and ""salesLine.find()""";
    // unknown.update();
    /* Other::update(); */
    unknown.update();
    update();
    Other::update();
    salesLine.find();
    SalesLine::update();
    typedParameter.LineNum;
    salesLine.LineNum = 1;
    salesLine.CustomNum = 2;
    SaleSLine::find();
    salesLine.update();
    memberBuffer.update();
    this.cleanup();
    {
        Other salesLine;
        salesLine.update();
    }
    salesLine.update();
}''') + _method("cleanup", "private void cleanup() {}"),
    ))
    view = _write(tmp_path, "AxView/ParentView.xml", _metadata(
        "AxView", "ParentView",
        methods=_method("getParent", "private static real getParent() {}"),
        extra="""<Fields>
    <AxViewField><Name>LineNum</Name><DataSource>Lines</DataSource>
        <DataField>LineNum</DataField></AxViewField>
    <AxViewField><Name>ParentLineNum</Name><ViewMethod>getParent</ViewMethod></AxViewField>
</Fields><ViewMetadata><DataSources><AxQuerySimpleRootDataSource>
    <Name>Lines</Name><Table>SalesLine</Table>
</AxQuerySimpleRootDataSource></DataSources></ViewMetadata>""",
    ))
    _write(tmp_path, "AxClass/Helper_Extension.xml", _metadata(
        "AxClass", "Helper_Extension",
        declaration="[ExtensionOf(classStr(Helper))] final class Helper_Extension {}",
    ))
    _write(tmp_path, "AxClass/config.xml", "<config><AxClass/></config>")
    output = tmp_path / "graphify-out"
    env = {**os.environ, "GRAPHIFY_OUT": str(output)}
    result = subprocess.run(
        [sys.executable, "-m", "graphify", "extract", ".", "--code-only", "--no-cluster"],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    graph = json.loads((output / "graph.json").read_text(encoding="utf-8"))
    nodes = {n["label"]: n for n in graph["nodes"]}
    assert "config.xml" not in nodes
    for label, path, code in (
        ("Helper.renumber()", helper, "public void renumber"),
        ("SalesLine.LineNum", sales_line, "<Name>LineNum"),
        ("SalesLine.update()", sales_line, "public void update"),
    ):
        assert nodes[label]["source_location"] == _line(path, code)
        assert Path(nodes[label]["source_file"]).name == path.name

    edges = _edges(graph)
    caller = "Helper.renumber()"
    expected = [
        ("SalesLine.LineNum", "references", "field_write", "salesLine.LineNum = 1"),
        ("SalesLine.Custom.CustomNum", "references", "field_write", "salesLine.CustomNum = 2"),
        ("SalesLine.find()", "calls", "static_call", "SaleSLine::find()"),
        ("Helper.cleanup()", "calls", "typed_member_call", "this.cleanup()"),
    ]
    for label, relation, context, code in expected:
        edge = edges[caller, label, relation]
        assert edge["context"] == context
        assert edge["source_location"] == _line(helper, code)
    # Only the block in which the receiver is explicitly declared Other can
    # resolve there. The untyped, unqualified and non-static calls above cannot.
    other_line = helper.read_text().splitlines().index("        salesLine.update();") + 1
    other_call = edges[caller, "Other.update()", "calls"]
    assert other_call["source_location"] == f"L{other_line}"
    assert other_call["context"] == "typed_member_call"
    assert edges[caller, "SalesLine.update()", "calls"]["source_location"] == _line(
        helper, "    salesLine.update();",
    )
    assert edges["ParentView.LineNum", "SalesLine.LineNum", "references"]["source_location"] == (
        _line(view, "<DataField>LineNum")
    )
    assert ("ParentView.ParentLineNum", "ParentView.getParent()", "references") in edges
    assert ("SalesLine.Custom", "SalesLine", "inherits") in edges
    assert ("Helper_Extension", "Helper", "inherits") in edges

    with helper.open("a", encoding="utf-8") as source:
        source.write("<!-- Change only the caller. -->\n")
    result = subprocess.run(
        [sys.executable, "-m", "graphify", "update", ".", "--no-cluster"],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "re-extracting 1 of" in result.stdout
    updated = _edges(json.loads((output / "graph.json").read_text(encoding="utf-8")))
    for target, relation in (
        ("SalesLine.LineNum", "references"), ("SalesLine.Custom.CustomNum", "references"),
        ("SalesLine.update()", "calls"), ("SalesLine.find()", "calls"),
    ):
        key = caller, target, relation
        assert updated[key]["source_location"] == edges[key]["source_location"]


def test_d365_service_links_to_matching_class_and_operation(tmp_path):
    group = _write(tmp_path, "AxServiceGroup/Group.xml", """
<AxServiceGroup><Name>Group</Name>
<Services><AxServiceGroupService><Name>ServiceAlias</Name><Service>Posting</Service>
</AxServiceGroupService></Services></AxServiceGroup>
""")
    service = _write(tmp_path, "AxService/Posting.xml", """
<AxService><Name>Posting</Name><Class>Posting</Class>
<ServiceOperations><AxServiceOperation><Name>Transmit</Name><Method>post</Method>
</AxServiceOperation></ServiceOperations></AxService>
""")
    service_class = _write(tmp_path, "AxClass/Posting.xml", _metadata(
        "AxClass", "Posting", methods=_method("post", "public void post() {}"),
    ))
    edges = _edges(extract([group, service, service_class], cache_root=tmp_path, root=tmp_path))
    assert ("Group (service group)", "Posting (service)", "references") in edges
    assert ("Posting (service)", "Posting", "references") in edges
    assert ("Posting.Transmit (service operation)", "Posting.post()", "references") in edges


def test_d365_duplicate_types_and_untyped_receivers_do_not_guess(tmp_path):
    caller = _write(tmp_path, "AxClass/Caller.xml", _metadata(
        "AxClass", "Caller", methods=_method("run", """public void run()
{
    SalesLine lines;
    lines.update();
    other.unrelated();
    unrelated();
}"""),
    ))
    table = _metadata("AxTable", "SalesLine", methods=_method("update", "public void update() {}"))
    first = _write(tmp_path, "first/AxTable/SalesLine.xml", table)
    second = _write(tmp_path, "second/AxTable/SalesLine.xml", table)
    other = _write(tmp_path, "AxClass/Other.xml", _metadata(
        "AxClass", "Other", methods=_method("unrelated", "public void unrelated() {}"),
    ))
    graph = extract([caller, first, second, other], cache_root=tmp_path, root=tmp_path)
    assert any(n["label"] == "SalesLine.update()" for n in graph["nodes"])
    assert not any(e["relation"] == "calls" for e in graph["edges"])
