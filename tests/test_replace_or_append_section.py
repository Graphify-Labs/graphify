"""#1688 - graphify's shared-file section update must not destroy user content.

_replace_or_append_section used to locate its marker (`## graphify`) as a
substring, so a bullet or inline reference to the section became the replace
anchor and every line from there to the next heading was deleted. The marker is
now matched only as an exact heading line.

Also covers #3791: when no boundary_prefix heading follows the marker, the
section used to be replaced/removed all the way to EOF, silently destroying a
user's own trailing content that simply uses a different heading level (most
commonly: an H1 `# graphify` marker followed by the user's own H2 heading).
"""
from __future__ import annotations

from graphify.__main__ import _replace_or_append_section, _skill_registration
from graphify.install import _remove_marker_section, _SKILL_REGISTRATION_MARKER

MARKER = "## graphify"
NEW = "## graphify\n\nThis project has a knowledge graph at graphify-out/.\n"


def test_inline_reference_to_marker_is_not_treated_as_the_section():
    before = (
        "# My Project\n\n"
        "## Setup\n"
        "- See the `## graphify` section for graph usage.\n\n"
        "## Release Process\n"
        "Critical steps that must not be lost.\n"
    )
    after = _replace_or_append_section(before, MARKER, NEW)
    assert "See the `## graphify` section" in after       # bullet preserved
    assert "Critical steps that must not be lost" in after  # later section preserved
    assert "knowledge graph at graphify-out/" in after      # section still added


def test_real_section_is_replaced_in_place():
    before = (
        "# P\n\n## Setup\n- do things\n\n"
        "## graphify\n\nOLD text.\n\n"
        "## Release\nkeep me\n"
    )
    after = _replace_or_append_section(before, MARKER, NEW)
    assert "OLD text." not in after
    assert "knowledge graph at graphify-out/" in after
    assert "do things" in after and "keep me" in after


def test_reinstall_is_idempotent():
    once = _replace_or_append_section("# P\n\n## Setup\n- x\n", MARKER, NEW)
    twice = _replace_or_append_section(once, MARKER, NEW)
    assert once.split("\n").count(MARKER) == 1
    assert twice.split("\n").count(MARKER) == 1


def test_append_when_no_real_heading():
    before = "# P\n\n## Setup\n- x\n"
    after = _replace_or_append_section(before, MARKER, NEW)
    assert "- x" in after
    assert after.split("\n").count(MARKER) == 1


def test_prefers_last_heading_when_duplicated():
    before = "## graphify\nstale early copy\n\n## Other\nmid\n\n## graphify\nreal trailing copy\n"
    after = _replace_or_append_section(before, MARKER, NEW)
    # the trailing real section is replaced; the earlier stray heading + the
    # user's "mid" content are left intact
    assert "mid" in after
    assert "knowledge graph at graphify-out/" in after


def test_h1_marker_never_destroys_a_trailing_h2_user_section():
    """#3791's exact reported shape: an H1 registration marker followed by
    the user's own H2 heading, which never matches an H1 boundary_prefix."""
    h1_marker = "# graphify"
    registration = (
        "# graphify\n"
        "- **graphify** (`~/.claude/skills/graphify/SKILL.md`) - trigger info\n"
        "When the user types `/graphify`, use the installed skill.\n"
    )
    before = (
        "# graphify\n"
        "- **graphify** (`old/path/SKILL.md`) - trigger info\n"
        "When the user types `/graphify`, use the installed skill.\n"
        "\n"
        "## My own rules\n"
        "- Never touch the payments module without review.\n"
        "- Always run the full suite before merging.\n"
    )
    after = _replace_or_append_section(before, h1_marker, registration, boundary_prefix="# ")
    assert "## My own rules" in after
    assert "Never touch the payments module without review." in after
    assert "Always run the full suite before merging." in after
    # An H1 marker's own body never contains a heading-shaped line, so the
    # H2 heading here is unambiguously the section's real end even without
    # a sentinel -- the old registration is replaced cleanly in place, not
    # appended as a duplicate (PR 3803 review).
    assert after.count("# graphify") == 1
    assert "old/path/SKILL.md" not in after


def test_h1_marker_removal_never_destroys_a_trailing_h2_user_section():
    """The uninstall-side counterpart: removing an H1-marked section must not
    eat a trailing H2 user section either (#3791)."""
    h1_marker = "# graphify"
    before = (
        "# graphify\n"
        "- registration line\n"
        "\n"
        "## My own rules\n"
        "- keep this rule\n"
    )
    out = _remove_marker_section(before, h1_marker, boundary_prefix="# ")
    # No end marker and no exact H1 boundary_prefix match, but an H1 marker's
    # own body is documented to never contain a heading-shaped line, so the
    # H2 heading here is unambiguously a separate section, not graphify's
    # own content -- the removal correctly stops there instead of either
    # guessing past it (the #3791 bug) or refusing to act at all (PR 3803
    # review: this used to be treated as merely "ambiguous, leave alone",
    # which was safe but needlessly conservative for an H1 marker
    # specifically, where no such ambiguity actually exists).
    assert out is not None
    assert "registration line" not in out
    assert "## My own rules" in out and "- keep this rule" in out


def test_no_heading_at_all_after_marker_is_still_safely_replaced_to_eof():
    """When the marker's own old block is genuinely the last content in the
    file (no heading of any level follows, legacy content predating the end
    marker), falling through to EOF is safe and must still work -- this is
    the #580 upgrade-in-place guarantee, not weakened by the #3791 fix."""
    before = "# My Project\n\nSome description.\n\n" + NEW.replace(
        "knowledge graph at graphify-out/.", "OLD stale wording with no heading after it."
    )
    after = _replace_or_append_section(before, MARKER, NEW)
    assert "OLD stale wording" not in after
    assert "knowledge graph at graphify-out/" in after
    assert "# My Project" in after and "Some description." in after


def test_fresh_write_and_reinstall_produce_byte_identical_output():
    """#3791 follow-up: the very first write (no prior marker at all) must
    carry the same end marker formatting as a later replace, or a second
    install call wrongly thinks the content changed and re-writes needlessly."""
    first = _replace_or_append_section("", MARKER, NEW)
    second = _replace_or_append_section(first, MARKER, NEW)
    assert first == second


def test_an_orphaned_legacy_generation_never_swallows_user_content_around_it():
    """Review finding on PR 3803: with two marker occurrences (an orphaned
    generation from a prior tier-4 append, and the current sentinel-bounded
    one), plus a user section BEFORE the orphan and another AFTER the
    current section, every piece of unrelated content must survive both a
    re-install and an uninstall -- the sentinel search anchors only on the
    LAST occurrence and must never reach backward past it."""
    h1_marker = "# graphify"
    before = (
        "# graphify\n"
        "old content v1\n"
        "<!-- graphify-section-end -->\n"
        "\n"
        "## User Section A\n"
        "keep me\n"
        "\n"
        "# graphify\n"
        "old content v2\n"
        "<!-- graphify-section-end -->\n"
        "\n"
        "## User Section B\n"
        "keep me too\n"
    )
    registration = "# graphify\nnew content v3\n"
    after = _replace_or_append_section(before, h1_marker, registration, boundary_prefix="# ")
    assert "old content v1" in after  # orphaned generation untouched
    assert "## User Section A" in after and "keep me\n" in after
    assert "new content v3" in after  # the active generation was updated
    assert "## User Section B" in after and "keep me too" in after

    removed = _remove_marker_section(before, h1_marker, boundary_prefix="# ")
    assert removed is not None
    assert "old content v1" not in removed and "old content v2" not in removed
    assert "## User Section A" in removed and "keep me\n" in removed
    assert "## User Section B" in removed and "keep me too" in removed


def test_a_heading_inserted_before_a_misplaced_end_marker_is_never_swallowed():
    """Review finding on PR 3803: the end marker is an HTML comment, which
    renders invisibly in a markdown preview. A user who adds their own
    section by editing the file directly can easily insert it ABOVE the
    (invisible) end marker instead of below it. The search used to look for
    the sentinel first regardless of position, so it would find that later,
    misplaced sentinel and treat everything up to it -- including the
    user's own inserted heading and content -- as part of graphify's
    section, replacing all of it. The search must stop at whichever of the
    two (an earlier boundary_prefix heading, or the sentinel) is reached
    first when scanning forward, not always prefer the sentinel."""
    marker = "## graphify"
    before = (
        "## graphify\n"
        "registration content\n"
        "\n"
        "## User Section\n"
        "important user content\n"
        "\n"
        "<!-- graphify-section-end -->\n"
        "\n"
        "## Another Section\n"
        "more content\n"
    )
    after = _replace_or_append_section(before, marker, "## graphify\nNEW content\n")
    assert "important user content" in after
    assert "more content" in after
    assert "NEW content" in after

    removed = _remove_marker_section(before, marker)
    assert removed is not None
    assert "important user content" in removed
    assert "more content" in removed
    assert "registration content" not in removed


def test_an_h1_marker_never_swallows_a_lower_level_heading_before_a_misplaced_sentinel():
    """Review finding on PR 3803: the fix above only stopped the scan at an
    EXACT boundary_prefix match, so for an H1 marker (boundary_prefix "# ")
    a user's own H2 heading -- which never starts with "# " -- was skipped
    right over, letting a later, misplaced sentinel still swallow it. An H1
    marker's own body is documented to never contain a heading-shaped line
    at all, so for that marker level specifically, ANY heading (not just an
    exact boundary_prefix match) must stop the scan."""
    h1_marker = "# graphify"
    before = (
        "# graphify\n"
        "registration content\n"
        "\n"
        "## User Section\n"
        "important user content\n"
        "\n"
        "<!-- graphify-section-end -->\n"
        "\n"
        "## Another Section\n"
        "more content\n"
    )
    after = _replace_or_append_section(
        before, h1_marker, "# graphify\nNEW content\n", boundary_prefix="# "
    )
    assert "important user content" in after
    assert "more content" in after
    assert "NEW content" in after
    assert "registration content" not in after

    removed = _remove_marker_section(before, h1_marker, boundary_prefix="# ")
    assert removed is not None
    assert "important user content" in removed
    assert "more content" in removed
    assert "registration content" not in removed


def test_a_comment_line_inside_a_fenced_code_block_is_never_a_heading_boundary():
    """Review finding on PR 3803: a "#"-led shell/Python comment inside a
    fenced code block matches the same ATX-heading pattern used for the H1
    "any heading ends it" rule, but is not a heading at all. Without fence
    tracking, a top-level marker's own example code block got split in two
    on its own inner comment line, and the closing fence ended up orphaned
    in the "kept" tail with no matching opener."""
    h1_marker = "# graphify"
    before = (
        "# graphify\n"
        "registration content\n"
        "```python\n"
        "# a comment that looks like a heading\n"
        "x = 1\n"
        "```\n"
        "\n"
        "## User Section\n"
        "important user content\n"
    )
    after = _replace_or_append_section(
        before, h1_marker, "# graphify\nNEW content\n", boundary_prefix="# "
    )
    assert after.count("```") % 2 == 0, "the fence must not be split in two"
    assert "important user content" in after
    assert "NEW content" in after
    assert "registration content" not in after


def test_a_fenced_comment_in_trailing_content_does_not_block_a_clean_remove():
    """The flip side of the fence finding: a legacy (sentinel-less) H1
    section followed by real user content whose own example fence contains
    a "#" comment must still be recognized correctly -- the user's real
    "## My own rules" heading is the boundary, not the fenced comment line,
    so the removal is clean rather than being left ambiguously untouched."""
    h1_marker = "# graphify"
    before = (
        "# graphify\n"
        "registration content\n"
        "\n"
        "## My own rules\n"
        "Example:\n"
        "```bash\n"
        "# run this command\n"
        "echo hi\n"
        "```\n"
    )
    removed = _remove_marker_section(before, h1_marker, boundary_prefix="# ")
    assert removed is not None
    assert "## My own rules" in removed
    assert "echo hi" in removed


def test_a_different_fence_character_inside_an_open_fence_does_not_close_it():
    """Review finding on PR 3803: fence tracking toggled on ANY fence line,
    backtick or tilde, as if the two were interchangeable. CommonMark closes
    a fence only on a line of the SAME character it opened with, so a tilde
    fenced example that itself demonstrates backtick fences as literal text
    must not have that backtick line mistaken for closing it -- a heading
    line still inside the tilde fence would otherwise wrongly end the scan
    early, which is exactly the #3791 data loss bug this file exists to
    prevent."""
    h1_marker = "# graphify"
    before = (
        "# graphify\n"
        "registration content\n"
        "~~~markdown\n"
        "To open a fenced block, write:\n"
        "```\n"
        "# this line is still inside the outer tilde fence\n"
        "~~~\n"
        "\n"
        "## User Section\n"
        "important user content\n"
    )
    after = _replace_or_append_section(
        before, h1_marker, "# graphify\nNEW content\n", boundary_prefix="# "
    )
    assert "important user content" in after
    assert "NEW content" in after
    assert "registration content" not in after
    assert "still inside the outer tilde fence" not in after


def test_an_indented_sibling_heading_is_still_recognized_as_a_boundary():
    """Review finding on PR 3803: the boundary_prefix check matched against
    the RAW line, while every other check in this same condition (the ATX
    heading regex) matches against the stripped line. A sibling heading
    indented by a couple of spaces is still a real ATX heading per
    CommonMark, so matching the raw line missed it as a boundary even though
    the ATX check a few lines later would have caught the same line once
    stripped -- an inconsistency between two branches of one condition."""
    h2_marker = "## graphify"
    before = (
        "## graphify\n"
        "registration content\n"
        "  ## User Section\n"
        "important user content\n"
    )
    after = _replace_or_append_section(
        before, h2_marker, "## graphify\nNEW content\n", boundary_prefix="## "
    )
    assert "important user content" in after
    assert "NEW content" in after
    assert "registration content" not in after


def _legacy_skill_registration(skill_path: str = "old/path/SKILL.md") -> str:
    return _skill_registration(skill_path)


def test_legacy_skill_registration_bound_by_template_keeps_a_following_h2_section():
    """DanielCvz1's PR 3803 review: a legacy (sentinelless) skill
    registration followed by the user's own ## section lost nothing before
    this fix either, but a non heading tail right under the marker did, see
    the next few tests for those shapes."""
    before = _legacy_skill_registration() + "\n## My rules\n- keep this\n"
    after = _replace_or_append_section(
        before, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    assert "## My rules" in after and "- keep this" in after
    assert "old/path/SKILL.md" not in after
    assert after.count(_SKILL_REGISTRATION_MARKER) == 1


def test_legacy_skill_registration_bound_by_template_keeps_plain_text_with_no_heading():
    """DanielCvz1's PR 3803 review, row 4: plain text directly under a
    legacy registration with no heading anywhere used to be swallowed to
    EOF, since nothing heading shaped ever told the old scan to stop short
    of the template's own end."""
    before = _legacy_skill_registration() + "\nAlways run the tests first.\n"
    after = _replace_or_append_section(
        before, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    assert "Always run the tests first." in after
    assert "old/path/SKILL.md" not in after


def test_legacy_skill_registration_bound_by_template_keeps_text_before_a_later_heading():
    """DanielCvz1's PR 3803 review, row 5: plain text between a legacy
    registration and the user's own heading used to be swallowed up to that
    heading, since the old scan treated everything before the first heading
    shaped line as graphify's own."""
    before = _legacy_skill_registration() + "\nAlways run the tests first.\n\n## My rules\n- keep this\n"
    after = _replace_or_append_section(
        before, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    assert "Always run the tests first." in after
    assert "## My rules" in after and "- keep this" in after
    assert "old/path/SKILL.md" not in after


def test_legacy_skill_registration_bound_by_template_keeps_another_tools_html_comment():
    """DanielCvz1's PR 3803 review, row 3: another tool's own HTML comment
    block sitting directly under a legacy registration, before that tool's
    own heading, used to be swallowed along with the registration, since
    neither an HTML comment nor blank line stopped the old scan."""
    before = (
        _legacy_skill_registration()
        + "<!-- BEGIN other-tool -->\n<!-- managed by another tool -->\n\n# Other tool section\ntext\n"
    )
    after = _replace_or_append_section(
        before, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    assert "<!-- BEGIN other-tool -->" in after
    assert "<!-- managed by another tool -->" in after
    assert "# Other tool section" in after and "text" in after
    assert "old/path/SKILL.md" not in after


def test_legacy_skill_registration_template_bound_install_is_idempotent():
    """A template bound legacy registration must settle to a byte stable
    result after one reinstall, the same guarantee every other install path
    already carries."""
    before = _legacy_skill_registration() + "\nAlways run the tests first.\n"
    once = _replace_or_append_section(
        before, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    twice = _replace_or_append_section(
        once, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    assert once == twice


def test_legacy_skill_registration_removal_keeps_non_heading_tail_content():
    """The uninstall side counterpart to the template bound install tests
    above: removing a legacy registration must not eat plain trailing text
    that was never part of the template."""
    before = _legacy_skill_registration() + "\nAlways run the tests first.\n"
    removed = _remove_marker_section(before, _SKILL_REGISTRATION_MARKER, boundary_prefix="# ")
    assert removed is not None
    assert "Always run the tests first." in removed
    assert "old/path/SKILL.md" not in removed


def test_skill_registration_body_that_does_not_match_the_template_still_refreshes():
    """#3668: a hand edited registration body whose wording no longer
    matches the current template (so the template bound check does not
    apply at all) must still be replaced wholesale on reinstall, falling
    back to the narrower general heuristic rather than being preserved as
    if it were a stranger's own content."""
    before = f"{_SKILL_REGISTRATION_MARKER}\nan old, hand edited line that does not match the current registration text\n"
    after = _replace_or_append_section(
        before, _SKILL_REGISTRATION_MARKER, _skill_registration(), boundary_prefix="# "
    )
    assert "an old, hand edited line" not in after
    assert "/graphify" in after
