"""Golden render tests for the five statutory forms.

Each form renders from the anonymised fixture with strict undefined handling.
A template that gains or loses a placeholder without a registry update fails
here instead of shipping a blank legal form.
"""
import io
import json
import re
import zipfile
from pathlib import Path

import pytest
from docx import Document

from app.services import form_specs, forms

FIXTURE = Path(__file__).parent / "fixtures" / "form_profile.json"
TEMPLATES = Path(forms.__file__).resolve().parent.parent / "templates"


def _form2_numbering():
    xml = zipfile.ZipFile(TEMPLATES / "forms" / "FORM2.docx").read(
        "word/numbering.xml"
    ).decode("utf-8")
    return xml


def test_form2_numbering_gives_bracket_numbers_room():
    """The [0001]-style number must fit its slot or it overprints the text."""
    xml = _form2_numbering()
    checked = 0
    for m in re.finditer(
        r"<w:abstractNum w:abstractNumId=\"\d+\">.*?</w:abstractNum>",
        xml,
        re.DOTALL,
    ):
        lvl = re.search(r"<w:lvl w:ilvl=\"0\"[^>]*>.*?</w:lvl>", m.group(0), re.DOTALL)
        text = re.search(r"<w:lvlText w:val=\"([^\"]*)\"", lvl.group(0))
        indent = re.search(r"<w:ind w:left=\"(\d+)\" w:hanging=\"(\d+)\"/>", lvl.group(0))
        if text and text.group(1).startswith("["):
            left, hanging = int(indent.group(1)), int(indent.group(2))
            # "[0001]" at 12pt bold is ~630 twips; the slot must clear it.
            assert hanging >= 700, f"number slot too narrow: {indent.group(0)}"
            assert left >= hanging + 180
            checked += 1
    assert checked >= 3, "expected the three [000%1]/[00%1] levels"


def test_form2_has_no_literal_figure_numbers():
    """Auto-numbering owns the [000N] prefixes; literals would double up."""
    doc = Document(TEMPLATES / "forms" / "FORM2.docx")
    doubles = [
        paragraph.text.strip()[:40]
        for paragraph in doc.paragraphs
        if re.match(r"\[000\d+\]", paragraph.text.strip())
    ]
    assert doubles == []


def test_form2_has_no_stray_punctuation_paragraphs():
    """No paragraph may start with a stray period or be a bare figure label."""
    doc = Document(TEMPLATES / "forms" / "FORM2.docx")
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        assert not text.startswith(". "), f"leading period: {text[:60]!r}"
        assert not re.match(r"^FIG\. \d+$", text), f"dangling figure line: {text!r}"


@pytest.fixture(scope="module")
def profile() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def context(profile) -> dict:
    questionnaire = dict(profile["questionnaire"])
    applicant = dict(profile["applicant"])
    inventors = list(profile["inventors"])
    agent = dict(profile["config"])
    context = forms.build_context(
        questionnaire=questionnaire,
        applicant=applicant,
        inventors=inventors,
        agent=agent,
        counts={
            "page_count": "13",
            "claim_count": "04",
            "claims_page_count": "01",
            "abstract_page_count": "01",
            "drawing_page_count": "02",
            "drawing_count": "02",
        },
    )
    figures = list(profile["figures"])
    for figure in figures:
        figure["image_bytes"] = _jpeg_bytes()
    return {**context, "_figures": figures}


def _jpeg_bytes() -> bytes:
    import cv2
    import numpy as np

    image = np.full((300, 400, 3), 240, dtype=np.uint8)
    cv2.rectangle(image, (10, 10), (390, 290), (20, 20, 20), 2)
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok
    return buffer.tobytes()


def _render(code: str, context: dict) -> tuple[bytes, dict, Document]:
    figures = context.get("_figures", []) if code == "DRAWINGS" else []
    payload, report = forms.render_form(code, dict(context), figures=figures)
    assert payload.startswith(b"PK")
    return payload, report, Document(io.BytesIO(payload))


def _template_variables(path: Path) -> set[str]:
    """Every placeholder in the body, headers and footers of a template."""
    names: set[str] = set()
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if name == "word/document.xml" or re.match(
                r"word/(header|footer)\d+\.xml$", name
            ):
                names.update(
                    re.findall(
                        r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}",
                        archive.read(name).decode("utf-8", errors="replace"),
                    )
                )
    return names


def test_all_spec_variables_exist_in_their_templates() -> None:
    for spec in form_specs.FORMS:
        path = (
            Path(forms.__file__).resolve().parent.parent
            / "templates"
            / spec.template
        )
        names = _template_variables(path)
        if spec.code == "DRAWINGS":
            assert "[[FIGURE_BLOCK]]" in zipfile.ZipFile(path).read(
                "word/document.xml"
            ).decode("utf-8", errors="replace")
            names.discard("applicant_name")
            names.discard("title_keyword")
        declared = set(spec.required) | set(spec.optional)
        assert names <= declared, (
            f"{spec.code} has undeclared placeholders: {sorted(names - declared)}"
        )


def test_form1_renders_applicant_inventors_title_and_warning(context) -> None:
    payload, report, doc = _render("FORM1", context)
    text = "\n".join(
        cell.text
        for table in doc.tables
        for row in table.rows
        for cell in row.cells
    )
    assert "Example Energy Labs" in text
    assert "Alice Example" in text
    assert "Bob Example" in text
    assert "SELF-CLEANING SOLAR ARRAY" in text
    assert "{{" not in text
    assert "MIT" not in text
    assert "Pranav" not in text
    body = "\n".join(paragraph.text for paragraph in doc.paragraphs)
    assert body.rstrip().endswith(forms.DISCLOSURE_TEXT)
    assert body.count(forms.DISCLOSURE_TEXT) == 1


def test_disclosure_states_not_legal_advice() -> None:
    """Every generated form must say it is not legal advice (ADR-008 §8)."""
    assert "not legal advice" in forms.DISCLOSURE_TEXT.lower()
    assert "professional" in forms.DISCLOSURE_TEXT.lower()


def test_form2_renders_narrative_prior_art_and_solution(context) -> None:
    payload, report, doc = _render("FORM2", context)
    body = "\n".join(paragraph.text for paragraph in doc.paragraphs)
    assert "US Patent No." not in body
    assert "JP Morgan" not in body
    assert "US 9,000,000: Manual panel washer" in body
    assert "A wiper travels on a rail" in body
    assert "Reduces cleaning labor." in body
    assert "self-cleaning solar array" in body
    assert "{{" not in body
    assert "four_lines_about_problem" not in body.lower().replace(" ", "_")
    assert "four_lines_about_solution" not in body.lower().replace(" ", "_")
    assert body.rstrip().endswith(forms.DISCLOSURE_TEXT)


def test_form3_renders_applicant_and_date(context) -> None:
    payload, report, doc = _render("FORM3", context)
    text = "\n".join(paragraph.text for paragraph in doc.paragraphs) + "\n".join(
        cell.text
        for table in doc.tables
        for row in table.rows
        for cell in row.cells
    )
    assert "Example Energy Labs" in text
    assert "MIT" not in text
    assert "19th day of February 2023" not in text
    assert "{{" not in text


def test_form5_renders_inventors(context) -> None:
    payload, report, doc = _render("FORM5", context)
    text = "\n".join(
        cell.text
        for table in doc.tables
        for row in table.rows
        for cell in row.cells
    )
    assert "Example Energy Labs" in text
    assert "Alice Example" in text
    assert "Bob Example" in text
    assert "MIT" not in text
    assert "{{" not in text


def test_drawings_embeds_selected_figures(context) -> None:
    payload, report, doc = _render("DRAWINGS", context)
    assert report["figures_embedded"] == ["fig-1", "fig-2"]
    assert report["figures_omitted"] == []
    assert "[[FIGURE_BLOCK]]" not in "\n".join(
        paragraph.text for paragraph in doc.paragraphs
    )
    captions = [
        paragraph.text
        for paragraph in doc.paragraphs
        if paragraph.text.startswith("FIG.")
    ]
    assert len(captions) == 2
    assert "Exploded view" in captions[0]


def test_drawings_without_figures_renders_notice(context) -> None:
    payload, report = forms.render_form(
        "DRAWINGS", dict(context), figures=[]
    )
    doc = Document(io.BytesIO(payload))
    assert any(
        forms.NO_DRAWINGS_LINE in paragraph.text for paragraph in doc.paragraphs
    )
    assert report["figures_embedded"] == []


def test_missing_required_values_fail_closed(context) -> None:
    thin = {key: value for key, value in context.items() if key != "title_keyword"}
    with pytest.raises(forms.FormRenderError) as exc:
        forms.render_form("FORM1", thin)
    assert "title_keyword" in str(exc.value)


def test_blank_agent_and_counts_are_not_warnings(context) -> None:
    """A pro se draft legitimately has no agent and no fee-table counts."""
    thin = {key: value for key, value in context.items()}
    for key in form_specs.COUNT_KEYS:
        thin[key] = ""
    _, report = forms.render_form("FORM1", thin)
    assert report["warnings"] == []
    _, report = forms.render_form("FORM3", thin)
    assert report["warnings"] == []


def test_partial_agent_configuration_is_flagged(context) -> None:
    partial = {**context, "agent_name": "A. Agent"}
    _, report = forms.render_form("FORM3", partial)
    assert any(
        "agent details incomplete" in warning and "agent_inpa" in warning
        for warning in report["warnings"]
    )


def test_form2_blank_prior_art_is_the_only_warning(context) -> None:
    _, report = forms.render_form("FORM2", {**context, "prior_art": ""})
    assert report["warnings"] == ["prior_art is blank: the section renders empty"]


def test_caller_counts_cannot_override_authoritative_values(profile) -> None:
    questionnaire = dict(profile["questionnaire"])
    context = forms.build_context(
        questionnaire=questionnaire,
        applicant={
            "full_name_or_org_name": "Example Energy Labs",
            "country": "India",
            "address": "1 Test Street",
        },
        inventors=[],
        agent={},
        counts={
            "applicant_name": "Evil Override",
            "title_keyword": "SHOUTING",
            "page_count": "13",
            "not_a_variable": "x",
        },
    )
    assert context["applicant_name"] == "Example Energy Labs"
    assert context["title_keyword"] == "SELF-CLEANING SOLAR ARRAY"
    assert context["page_count"] == "13"
    assert "not_a_variable" not in context


def test_form2_has_no_sample_specific_prose() -> None:
    """The reference pack's software-system prose must not ship in filings."""
    doc = Document(TEMPLATES / "forms" / "FORM2.docx")
    text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
    for phrase in (
        "wireless handset",
        "Autonomous Systems",
        "environment 100",
        "remote device103",
        "Natural language processing is concerned",
        "Deep learning is a subset",
        "Machine Learning Algorithms",
        # Fabricated reference numerals and software-domain boilerplate from
        # the same reference pack (no filing may invent (200)-style numbers
        # or define microprocessor circuitry in a generic template).
        "circuitry",
        "(200)",
        "(300)",
        "microprocessor",
        "baseband",
        "firmware",
        "executable content",
    ):
        assert phrase not in text, f"sample-specific prose remains: {phrase!r}"


def test_form2_method_claim_references_the_method() -> None:
    """The method dependent claim must not copy the system claim."""
    doc = Document(TEMPLATES / "forms" / "FORM2.docx")
    texts = [" ".join(p.text.split()) for p in doc.paragraphs]
    system_claims = [t for t in texts if t.startswith("The system of claims 1,")]
    method_claims = [t for t in texts if t.startswith("The method of claim 3,")]
    assert len(system_claims) == 1, system_claims
    assert len(method_claims) == 1, method_claims


def test_seven_inventors_render(profile) -> None:
    questionnaire = dict(profile["questionnaire"])
    profile_inventors = [
        {"full_name": f"Inventor {index}", "country": "India", "address": "Addr"}
        for index in range(1, 8)
    ]
    rebuilt = forms.build_context(
        questionnaire=questionnaire,
        applicant={
            "full_name_or_org_name": "Example Energy Labs",
            "country": "India",
            "address": "1 Test Street",
        },
        inventors=profile_inventors,
        agent={},
        counts={},
    )
    assert rebuilt["inventor7_name"] == "Inventor 7"
    payload, _ = forms.render_form("FORM1", rebuilt)
    doc = Document(io.BytesIO(payload))
    text = "\n".join(
        cell.text
        for table in doc.tables
        for row in table.rows
        for cell in row.cells
    )
    assert "Inventor 7" in text
    assert "{{" not in text


def test_form2_substitutes_figure_markers_with_sheet_numbers(context) -> None:
    """Inline [[FIG:alias]] markers must render as FIG. N, never verbatim."""
    marked = dict(context)
    marked["exemplary_scenario"] = (
        "Each morning the wiper [[FIG:fig-r1]] sweeps the panel, "
        "driven along the rail [[FIG:fig-r2]]."
    )
    figures = [
        {
            "alias": "fig-r1",
            "label": "FIG. 1",
            "caption": "Wiper",
            "image_bytes": _jpeg_bytes(),
        },
        {
            "alias": "fig-r2",
            "label": "FIG. 2",
            "caption": "Rail",
            "image_bytes": _jpeg_bytes(),
        },
    ]
    payload, _ = forms.render_form("FORM2", marked, figures=figures)
    body = "\n".join(paragraph.text for paragraph in Document(io.BytesIO(payload)).paragraphs)
    assert "[[FIG:" not in body
    assert "FIG. 1" in body
    assert "FIG. 2" in body


def test_form2_unknown_figure_marker_fails_closed(context) -> None:
    """A marker for a drawing that is not embedded must fail, not ship."""
    marked = dict(context)
    marked["exemplary_scenario"] = "See the wiper [[FIG:fig-gone]]."
    figures = [
        {
            "alias": "fig-r1",
            "label": "FIG. 1",
            "caption": "Wiper",
            "image_bytes": _jpeg_bytes(),
        },
    ]
    with pytest.raises(forms.FormRenderError) as exc:
        forms.render_form("FORM2", marked, figures=figures)
    assert "fig-gone" in str(exc.value)
