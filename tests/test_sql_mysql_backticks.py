"""Regression tests for MySQL/MariaDB backtick-delimited identifiers in SQL recovery."""
from __future__ import annotations

from pathlib import Path

from graphify.extractors.sql import _scan_sql, extract_sql


def test_mysql_backtick_procedure_trigger_and_table_recovery(tmp_path: Path) -> None:
    sql = """\
CREATE TABLE `app`.`sessions` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `updated_at` DATETIME NOT NULL DEFAULT current_timestamp() ON UPDATE current_timestamp(),
  PRIMARY KEY (`id`)
) ENGINE=InnoDB;

CREATE TABLE `events` (
  `id` INT PRIMARY KEY,
  `session_id` INT REFERENCES `app`.`sessions`(`id`)
);

CREATE TRIGGER `trg_events_audit`
AFTER INSERT ON `events`
FOR EACH ROW BEGIN
  INSERT INTO `audit_log` VALUES (NEW.`id`);
END;

CREATE PROCEDURE `app`.`usp_prune_sessions`(IN cutoff INT)
BEGIN
  DELETE FROM `app`.`sessions` WHERE `id` < cutoff;
END;
"""
    p = tmp_path / "mysql_dump.sql"
    p.write_text(sql, encoding="utf-8")
    res = extract_sql(p)

    by_label = {n["label"]: n for n in res["nodes"]}
    assert "`app`.`sessions`" in by_label
    assert "`events`" in by_label
    assert "`trg_events_audit`" in by_label
    assert "`app`.`usp_prune_sessions`()" in by_label

    edges = {(e["source"], e["relation"], e["target"]) for e in res["edges"]}
    trig_id = by_label["`trg_events_audit`"]["id"]
    events_id = by_label["`events`"]["id"]
    proc_id = by_label["`app`.`usp_prune_sessions`()"]["id"]
    sessions_id = by_label["`app`.`sessions`"]["id"]

    assert (trig_id, "triggers", events_id) in edges
    assert (proc_id, "writes_to", sessions_id) in edges


def test_mysql_backtick_table_in_error_node_is_recovered(tmp_path: Path) -> None:
    # Exact MySQL/MariaDB #4613 shape (DEFAULT current_timestamp() + KEY) with backticks.
    sql = """\
CREATE TABLE `metrics` (
  `id` INT NOT NULL,
  `created_at` datetime NOT NULL DEFAULT current_timestamp(),
  `updated_at` datetime DEFAULT NULL ON UPDATE current_timestamp(),
  KEY `idx_x` (`id`)
);

CREATE TABLE `reports` (
  `id` INT NOT NULL,
  `metric_id` INT REFERENCES `metrics`(`id`)
);

CREATE PROCEDURE `usp_read_metrics`()
BEGIN
  SELECT * FROM `metrics`;
END;
"""
    p = tmp_path / "mysql_err_table.sql"
    p.write_text(sql, encoding="utf-8")
    res = extract_sql(p)

    by_label = {n["label"]: n for n in res["nodes"]}
    assert "`metrics`" in by_label
    assert by_label["`metrics`"].get("source_location") == "L1"
    assert "`reports`" in by_label
    assert "`usp_read_metrics`()" in by_label

    edges = {(e["source"], e["relation"], e["target"]) for e in res["edges"]}
    assert (by_label["`reports`"]["id"], "references", by_label["`metrics`"]["id"]) in edges
    assert (by_label["`usp_read_metrics`()"]["id"], "reads_from", by_label["`metrics`"]["id"]) in edges


def test_mysql_backtick_alias_and_unterminated_span_do_not_fabricate_nodes(tmp_path: Path) -> None:
    sql = """\
CREATE PROCEDURE `real_proc`()
BEGIN
  SELECT 1 AS `CREATE PROCEDURE fake_from_alias`;
  SELECT `unterminated -- CREATE PROCEDURE fake_after_comment
  SELECT 2 AS `ok``tick`;
END;
"""
    p = tmp_path / "mysql_alias.sql"
    p.write_text(sql, encoding="utf-8")
    res = extract_sql(p)

    labels = {n["label"] for n in res["nodes"]}
    assert "`real_proc`()" in labels
    assert "fake_from_alias()" not in labels
    assert "fake_after_comment()" not in labels

    # Escaped doubled backticks stay one preserved ident span.
    masked, spans = _scan_sql("SELECT 1 AS `a``b`;")
    assert "`a``b`" in masked
    assert len(spans) == 1
    assert masked[spans[0][0] : spans[0][1]] == "`a``b`"
