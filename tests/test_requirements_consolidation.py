import json
from io import BytesIO

import pytest
from openpyxl import Workbook

from models.llm_schemas import ConsolidationResponse
from services.input_preparation import (
    DocumentReadError,
    SourceDocument,
    extract_text,
    read_documents_tolerant,
)
from services.json_generation import JsonGenerationError
from services.llm_types import LlmResult
from services.processing_report import group_by_category, make_item, read_error_item
from services.requirements_consolidation import (
    apply_merges,
    check_groups,
    consolidate_requirements,
)


def _req(source_id, title, **extra):
    return {
        "source_id": source_id,
        "title": title,
        "description": f"desc {title}",
        "acceptance_criteria": [],
        "business_rules": [],
        "systems": [],
        "platforms": [],
        "source_reference": f"ref {title}",
        "epic_id": "E1",
        **extra,
    }


def _merged(title="Unito"):
    return {
        "title": title,
        "description": "d",
        "acceptance_criteria": ["a"],
        "business_rules": [],
        "systems": [],
        "platforms": [],
    }


def _response(merges, report=()):
    return ConsolidationResponse.model_validate({"merges": merges, "report": list(report)})


def _xlsx(rows_by_sheet):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, rows in rows_by_sheet.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# ------------------------------------------------------------------ lettura


def test_xlsx_text_has_one_block_per_sheet_and_skips_empty_ones():
    content = _xlsx({"Regole": [["Campo", "Valore"], ["Tentativi", 3]], "Vuoto": [[None]]})
    text = extract_text(SourceDocument("regole.xlsx", content))
    assert "## Foglio: Regole" in text
    assert "Tentativi | 3" in text
    assert "Vuoto" not in text


def test_xlsx_without_data_is_an_error():
    with pytest.raises(DocumentReadError, match="nessun testo"):
        extract_text(SourceDocument("vuoto.xlsx", _xlsx({"A": [[None]]})))


def test_unreadable_non_markdown_is_skipped_and_reported():
    docs = [SourceDocument("a.md", b"# A"), SourceDocument("rotto.pdf", b"non un pdf")]
    texts, skipped = read_documents_tolerant(docs)
    assert len(texts) == 1 and "# FILE: a.md" in texts[0]
    assert [name for name, _ in skipped] == ["rotto.pdf"]


def test_unreadable_markdown_still_blocks():
    docs = [SourceDocument("a.md", b"\xff\xfe\x00bad"), SourceDocument("b.md", b"# B")]
    with pytest.raises(DocumentReadError, match="a.md"):
        read_documents_tolerant(docs)


def test_no_readable_document_is_an_error():
    with pytest.raises(DocumentReadError, match="rotto.pdf"):
        read_documents_tolerant([SourceDocument("rotto.pdf", b"x")])


# ---------------------------------------------------------------- unioni


def test_merge_takes_the_metadata_of_the_highest_priority_source():
    reqs = [
        _req("a.pdf", "A", source="GENERALE"),
        _req("x.md", "X", source="JIRA"),
        _req("b.md", "B", source="CONFLUENCE"),
        _req("c.docx", "C", source="GENERALE"),
    ]
    result, removed, _ = apply_merges(reqs, _response([{"requirement_refs": ["R1", "R3"], "merged": _merged(), "reason": "r"}]))
    assert removed == 1
    assert [r["title"] for r in result] == ["Unito", "X", "C"]
    merged = result[0]
    assert merged["source_id"] == "b.md" and merged["source"] == "CONFLUENCE"
    assert merged["source_reference"] == "ref B"
    assert merged["epic_id"] == "E1"
    assert [m["source_id"] for m in merged["merged_from"]] == ["a.pdf", "b.md"]
    assert "merged_from" not in result[1]  # untouched requirements are identical


def test_confluence_beats_jira_and_jira_beats_general():
    reqs = [_req("g.pdf", "G", source="GENERALE"), _req("j.md", "J", source="JIRA"), _req("c.md", "C", source="CONFLUENCE")]
    for refs, expected in ((["R1", "R2"], "j.md"), (["R2", "R3"], "c.md"), (["R1", "R3"], "c.md")):
        result, _, _ = apply_merges(reqs, _response([{"requirement_refs": refs, "merged": _merged(), "reason": "r"}]))
        merged = next(r for r in result if "merged_from" in r)
        assert merged["source_id"] == expected


def test_merged_requirement_keeps_both_jira_and_confluence_ids():
    reqs = [
        _req("j.md", "J", source="JIRA", jira_id="ONP-1", confluence_id=None),
        _req("c.md", "C", source="CONFLUENCE", jira_id=None, confluence_id="ONP-2"),
    ]
    result, _, _ = apply_merges(reqs, _response([{"requirement_refs": ["R1", "R2"], "merged": _merged(), "reason": "r"}]))
    assert (result[0]["jira_id"], result[0]["confluence_id"]) == ("ONP-1", "ONP-2")
    assert result[0]["source"] == "CONFLUENCE"


def test_merge_without_priority_uses_first_document():
    reqs = [_req("a.pdf", "A"), _req("b.docx", "B")]
    result, _, _ = apply_merges(reqs, _response([{"requirement_refs": ["R2", "R1"], "merged": _merged(), "reason": "r"}]))
    assert len(result) == 1 and result[0]["source_id"] == "a.pdf"


@pytest.mark.parametrize(
    "refs",
    [["R1"], ["R1", "R1"], ["R1", "R9"]],
)
def test_invalid_groups_are_rejected(refs):
    response = _response([{"requirement_refs": refs, "merged": _merged(), "reason": "r"}])
    with pytest.raises(JsonGenerationError):
        check_groups(response, 3)


def test_unknown_refs_and_tiny_groups_are_still_rejected():
    with pytest.raises(JsonGenerationError, match="inesistenti"):
        check_groups(_response([{"requirement_refs": ["R1", "R9"], "merged": _merged(), "reason": "r"}]), 3)
    with pytest.raises(JsonGenerationError, match="almeno due"):
        check_groups(_response([{"requirement_refs": ["R1"], "merged": _merged(), "reason": "r"}]), 3)


def _group(refs, title="T"):
    return {"requirement_refs": refs, "merged": _merged(title), "reason": "r"}


def test_find_violations_flags_same_document_repeats_and_shared_requirements():
    from services.requirements_consolidation import find_violations

    reqs = [
        _req("a.md", "R1"), _req("b.pdf", "R2"), _req("c.docx", "R3"), _req("c.docx", "R4"),
        _req("a.md", "R5"), _req("b.pdf", "R6"), _req("a.md", "R7"),
    ]
    valid = _group(["R1", "R2"], "valido")  # one requirement per document
    same_doc = _group(["R3", "R4"], "stesso documento")  # both from c.docx
    repeated = _group(["R5", "R7", "R6"], "ripetuto")  # R5 and R7 are both from a.md
    first_shared, second_shared = _group(["R2", "R3"], "x"), _group(["R3", "R1"], "y")  # R3 twice
    assert find_violations(_response([valid]), reqs) == {}
    problems = find_violations(_response([valid, same_doc, repeated]), reqs)
    assert sorted(problems) == [1, 2]
    assert "stesso documento" in problems[1][0] and "R3, R4" not in problems[1][0]
    assert "R5, R7" in problems[2][0] and "al massimo uno per documento" in problems[2][0]
    shared = find_violations(_response([first_shared, second_shared]), reqs)
    assert sorted(shared) == [0, 1] and "R3" in shared[0][0] and "un solo gruppo" in shared[0][0]


class _SequenceLlm:
    """Answers with the given payloads in order and records the prompts."""

    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.prompts = []

    def generate_json(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return LlmResult(json.dumps(self.payloads.pop(0)), prompt_tokens=10, output_tokens=5)


def _consolidate(tmp_path, llm, requirements):
    return consolidate_requirements(
        {"source_files": [], "requirements": requirements}, llm, raw_file=tmp_path / "raw.txt",
        json_file=tmp_path / "req.json", pre_file=tmp_path / "pre.json", prompt_file=tmp_path / "prompt.md",
    )


_FOUR = lambda: [_req("a.md", "A"), _req("b.pdf", "B"), _req("c.docx", "C"), _req("c.docx", "D")]  # noqa: E731


def test_valid_groups_need_a_single_request(tmp_path):
    llm = _SequenceLlm({"merges": [_group(["R1", "R2"], "Uno")], "report": []})
    result = _consolidate(tmp_path, llm, _FOUR())
    assert len(llm.prompts) == 1 and "CORREZIONI RICHIESTE" not in llm.prompts[0]
    assert [r["title"] for r in result.data["requirements"]] == ["Uno", "C", "D"]


def test_groups_that_break_the_rules_are_corrected_by_a_second_request(tmp_path):
    bad = {"merges": [_group(["R1", "R2"], "Uno"), _group(["R2", "R3"], "Due")], "report": []}  # R2 twice
    good = {"merges": [_group(["R1", "R2", "R3"], "Tutti")], "report": []}
    llm = _SequenceLlm(bad, good)
    result = _consolidate(tmp_path, llm, _FOUR())
    assert len(llm.prompts) == 2
    assert "CORREZIONI RICHIESTE" in llm.prompts[1] and "R2" in llm.prompts[1].split("CORREZIONI RICHIESTE")[1]
    assert [r["title"] for r in result.data["requirements"]] == ["Tutti", "D"]
    assert not [i for i in result.report if i["category"] == "possibile_duplicato"]
    assert result.usage.count("tokens:") == 2  # both requests are counted


def test_groups_still_wrong_after_the_correction_are_not_applied_and_are_reported(tmp_path):
    answer = {
        "merges": [_group(["R1", "R2"], "Valido"), _group(["R3", "R4"], "Stesso documento")],
        "report": [],
    }
    llm = _SequenceLlm(answer, answer)  # the model does not fix it
    result = _consolidate(tmp_path, llm, _FOUR())
    titles = [r["title"] for r in result.data["requirements"]]
    assert titles == ["Valido", "C", "D"]  # the valid group applied; C and D stay distinct, none lost
    item = next(i for i in result.report if i["category"] == "possibile_duplicato")
    assert item["requirement"] == "Stesso documento" and item["sources"] == ["c.docx"]
    assert item["decision"].startswith("Requisiti non uniti") and "stesso documento" in item["reason"]


def test_a_failing_correction_keeps_the_first_answer_without_its_invalid_groups(tmp_path):
    bad = {"merges": [_group(["R3", "R4"], "Stesso documento")], "report": []}
    llm = _SequenceLlm(bad, {"not": "valid"}, {"not": "valid"})  # the correction request fails twice
    result = _consolidate(tmp_path, llm, _FOUR())
    assert [r["title"] for r in result.data["requirements"]] == ["A", "B", "C", "D"]
    assert any(i["category"] == "possibile_duplicato" for i in result.report)


# ----------------------------------------------------------- servizio completo


class _FakeLlm:
    def __init__(self, payload):
        self.text = json.dumps(payload)
        self.prompts = []

    def generate_json(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return LlmResult(self.text)


def test_consolidate_requirements_end_to_end(tmp_path):
    data = {
        "source_files": [{"file_name": "a.md"}, {"file_name": "b.pdf"}],
        "requirements": [
            _req("a.md", "Annulla", source="CONFLUENCE"),
            _req("b.pdf", "Cancella", source="GENERALE"),
            _req("b.pdf", "Altro", source="GENERALE"),
        ],
    }
    entry = {
        "category": "conflitto_fonti",
        "requirement_ref": "R2",  # absorbed into the merged requirement
        "requirement": "Cancella",
        "sources": ["a.md", "b.pdf"],
        "primary_value": "3",
        "other_value": "5",
        "primary_source": "a.md",
        "other_source": "b.pdf",
        "decision": "mantenuto il valore della User Story Confluence",
        "reason": "Confluence è prioritaria",
        "suggestion": "Verificare con l'analista",
    }
    llm = _FakeLlm(
        {
            "merges": [{"requirement_refs": ["R1", "R2"], "merged": _merged(), "reason": "stesso"}],
            "report": [entry],
        }
    )
    result = consolidate_requirements(
        data,
        llm,
        raw_file=tmp_path / "raw.txt",
        json_file=tmp_path / "req.json",
        pre_file=tmp_path / "pre.json",
        prompt_file=tmp_path / "prompt.md",
    )
    assert (result.merged_groups, result.removed) == (1, 1)
    assert [r["title"] for r in result.data["requirements"]] == ["Unito", "Altro"]
    assert result.data["source_files"] == data["source_files"]
    assert len(json.loads((tmp_path / "pre.json").read_text(encoding="utf-8"))["requirements"]) == 3
    assert result.report[0]["category"] == "conflitto_fonti"
    # the report names the FINAL requirement (title and document), not the model's text
    assert result.report[0]["requirement"] == "Unito"
    assert result.report[0]["requirement_source"] == "a.md"
    assert (result.report[0]["primary_source"], result.report[0]["other_source"]) == ("a.md", "b.pdf")
    assert result.report[0]["suggestion"] == "Verificare con l'analista"
    assert "R3" in llm.prompts[0]
    assert '"source":"CONFLUENCE"' in llm.prompts[0].replace(" ", "")  # the origin reaches the model


# ------------------------------------------------------------------ report


def test_report_is_grouped_in_category_order_and_skips_empty_ones():
    items = [
        read_error_item("x.pdf", "illeggibile"),
        make_item("possibile_duplicato", requirement="A"),
        make_item("conflitto_fonti", requirement="B"),
    ]
    assert list(group_by_category(items)) == [
        "conflitto_fonti",
        "possibile_duplicato",
        "errore_elaborazione",
    ]


def test_unknown_report_category_is_rejected():
    with pytest.raises(ValueError):
        make_item("inventata")


def test_report_falls_back_to_the_model_title_when_the_ref_is_unknown(tmp_path):
    data = {"source_files": [], "requirements": [_req("a.md", "A"), _req("b.pdf", "B")]}
    entry = {
        "category": "ambiguo",
        "requirement_ref": "",
        "requirement": "Titolo del modello",
        "sources": ["b.pdf"],
        "primary_value": "",
        "other_value": "",
        "primary_source": "",
        "other_source": "",
        "decision": "d",
        "reason": "r",
        "suggestion": "",
    }
    result = consolidate_requirements(
        data,
        _FakeLlm({"merges": [], "report": [entry]}),
        raw_file=tmp_path / "raw.txt",
        json_file=tmp_path / "req.json",
        pre_file=tmp_path / "pre.json",
        prompt_file=tmp_path / "prompt.md",
    )
    assert result.report[0]["requirement"] == "Titolo del modello"
    assert result.report[0]["requirement_source"] == ""


# ------------------------------------------------------- PDF trascritti da Gemini


def _pdf_llm(text):
    return _FakeLlm({"text": text})


def test_pdf_is_transcribed_by_gemini_and_other_formats_are_not():
    from services.pdf_transcription import make_pdf_reader

    llm = _pdf_llm("# Titolo\n| A | B |\n|---|---|\n| 1 | 2 |")
    reader = make_pdf_reader(lambda: llm)
    docs = [SourceDocument("a.pdf", _pdf_with_pages(1)), SourceDocument("b.md", b"# B")]
    texts, skipped = read_documents_tolerant(docs, readers={".pdf": reader})
    assert not skipped
    assert "| A | B |" in texts[0] and "# FILE: a.pdf" in texts[0]
    assert "# FILE: b.md" in texts[1]
    assert len(llm.prompts) == 1  # only the PDF went to Gemini


def test_no_gemini_connection_without_pdf():
    from services.pdf_transcription import make_pdf_reader

    def factory():
        raise AssertionError("must not connect")

    reader = make_pdf_reader(factory)
    texts, _ = read_documents_tolerant([SourceDocument("b.md", b"# B")], readers={".pdf": reader})
    assert len(texts) == 1


def test_failed_transcription_falls_back_to_standard_text_and_is_reported():
    from pypdf import PdfWriter

    from services.pdf_transcription import make_pdf_reader

    class Broken:
        def generate_json(self, prompt, **kwargs):
            raise RuntimeError("boom")

    # a PDF with no text: the fallback has nothing to read either -> skipped
    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(buffer)
    fallbacks = []
    reader = make_pdf_reader(Broken, on_fallback=lambda n, r: fallbacks.append((n, r)))
    docs = [SourceDocument("a.md", b"# A"), SourceDocument("scan.pdf", buffer.getvalue())]
    texts, skipped = read_documents_tolerant(docs, readers={".pdf": reader})
    assert fallbacks and fallbacks[0][0] == "scan.pdf" and "boom" in fallbacks[0][1]
    assert [n for n, _ in skipped] == ["scan.pdf"]
    assert len(texts) == 1


def _pdf_with_pages(count):
    from pypdf import PdfWriter

    writer = PdfWriter()
    for i in range(count):
        writer.add_blank_page(100 + i, 100)  # the width identifies the page
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class _LimitedLlm:
    """Truncates the answer when the attached PDF has more than ``limit`` pages."""

    def __init__(self, limit):
        self.limit = limit
        self.calls = []

    def generate_json(self, prompt, *, files=(), **kwargs):
        from pypdf import PdfReader

        from services.llm_types import TruncatedResponseError

        pages = PdfReader(BytesIO(files[0][1])).pages
        self.calls.append(len(pages))
        if len(pages) > self.limit:
            raise TruncatedResponseError(LlmResult("", "MAX_TOKENS"))
        widths = [int(float(p.mediabox.width)) for p in pages]
        return LlmResult(json.dumps({"text": "W" + "-".join(map(str, widths))}))


def test_long_pdf_is_tried_whole_then_split_in_page_order():
    from services.pdf_transcription import transcribe_pdf

    llm = _LimitedLlm(limit=2)
    text = transcribe_pdf(SourceDocument("long.pdf", _pdf_with_pages(5)), llm)
    assert llm.calls[0] == 5  # first the whole document
    assert text == "W100-101\n\nW102\n\nW103-104"  # nothing lost, original order


def test_short_pdf_is_a_single_request():
    from services.pdf_transcription import transcribe_pdf

    llm = _LimitedLlm(limit=10)
    transcribe_pdf(SourceDocument("short.pdf", _pdf_with_pages(3)), llm)
    assert llm.calls == [3]


def test_single_page_too_long_falls_back_to_standard_text():
    from services.pdf_transcription import make_pdf_reader

    fallbacks = []
    reader = make_pdf_reader(
        lambda: _LimitedLlm(limit=0), on_fallback=lambda n, r: fallbacks.append(n)
    )
    _, skipped = read_documents_tolerant(
        [SourceDocument("a.md", b"# A"), SourceDocument("big.pdf", _pdf_with_pages(2))],
        readers={".pdf": reader},
    )
    assert fallbacks == ["big.pdf"]
    assert [n for n, _ in skipped] == ["big.pdf"]  # blank pages: no standard text either
