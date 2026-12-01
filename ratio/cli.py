"""CLI: run the Prove-phase spike over a folder of judgment PDFs.

Usage:
    python -m ratio.cli samples/

For each PDF: parse into paragraphs, extract a draft brief via the LLM
(cached by file hash + prompt version + model), quote-check every field,
and write outputs/<stem>.brief.json, outputs/<stem>.brief.md and a
pass-rate report (outputs/report.json plus a stdout summary).
Null fields count as failures in the pass rate.
Exit code 0 if the overall pass rate is >= 50% (the 2 Dec gate), else 1.
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from ratio.llm import CallStats, LLMClient, LlmError, PROMPT_VERSION, cache_key, file_sha256
from ratio.parse import Paragraph, ScannedPdfError, collect_warnings, parse_pdf
from ratio.schema import Brief, DocumentReport
from ratio.verify import brief_fields, verify_brief


def process_pdf(
    pdf_path: Path, client: LLMClient | None
) -> tuple[Brief | None, list[Paragraph], list, str | None, CallStats | None]:
    """Returns (brief, paragraphs, verify_results, error_message, llm_stats)."""
    paragraphs = parse_pdf(str(pdf_path))
    if not paragraphs:
        return None, paragraphs, [], "no paragraphs extracted", None
    if client is None:  # dry run: parse only, skip the LLM
        return None, paragraphs, [], None, None
    sha = file_sha256(pdf_path)
    key = cache_key(sha, PROMPT_VERSION, client.model)
    brief, stats = client.extract_brief(paragraphs, cache_key_str=key)
    results = verify_brief(brief, paragraphs)
    return brief, paragraphs, results, None, stats


def build_report(
    pdf_path: Path,
    brief: Brief | None,
    paragraphs: list[Paragraph],
    results: list,
    stats: CallStats | None,
) -> DocumentReport:
    verified = sum(1 for r in results if r.status == "verified")
    fuzzy = sum(1 for r in results if r.status == "verified (fuzzy)")
    null = sum(1 for r in results if r.status == "null")
    unverified = len(results) - verified - fuzzy - null
    total = len(results)
    word_counts = [len(p.text.split()) for p in paragraphs]
    sorted_words = sorted(word_counts)
    n = len(sorted_words)
    median_words = (
        sorted_words[n // 2] if n % 2 else (sorted_words[n // 2 - 1] + sorted_words[n // 2]) / 2
    ) if n else 0
    return DocumentReport(
        file=pdf_path.name,
        case_name=brief.case_name.value if brief else "",
        numbering=paragraphs[0].numbering if paragraphs else "app",
        paragraph_count=len(paragraphs),
        field_results=results,
        verified=verified,
        verified_fuzzy=fuzzy,
        unverified=unverified,
        null=null,
        total=total,
        pass_rate=((verified + fuzzy) / total) if total else 0.0,
        llm=stats.model_dump() if stats else {},
        warnings=collect_warnings(paragraphs)
        + (stats.coercions if stats else []),
        paragraph_stats={
            "median_words": median_words,
            "max_words": max(word_counts) if word_counts else 0,
        },
        issue_count=len(brief.issues) if brief else 0,
        obiter_count=len(brief.obiter) if brief else 0,
    )


def _write_brief_json(brief: Brief, results: list, report: DocumentReport, out_dir: Path, stem: str) -> None:
    status_by_name = {r.field_name: r.status for r in results}
    brief_out = brief.model_dump(mode="json")
    brief_out["_verify"] = {
        name: status_by_name.get(name) for name, _ in brief_fields(brief)
    }
    brief_out["_meta"] = {
        "prompt_version": PROMPT_VERSION,
        "numbering": report.numbering,
        "paragraph_count": report.paragraph_count,
        "pass_rate": report.pass_rate,
    }
    (out_dir / f"{stem}.brief.json").write_text(
        json.dumps(brief_out, indent=2, ensure_ascii=False), encoding="utf-8"
    )


_STATUS_LABEL = {
    "verified": "VERIFIED",
    "verified (fuzzy)": "VERIFIED (fuzzy)",
}


def _status_label(status: str) -> str:
    return _STATUS_LABEL.get(status, "CHECK SOURCE")


def _para_label(paragraphs: dict[int, Paragraph], para_no: int | None) -> str:
    if para_no is None:
        return "—"
    para = paragraphs.get(para_no)
    if para is not None and para.label:
        return para.label
    return str(para_no)


def _write_brief_md(
    brief: Brief,
    results: list,
    paragraphs: list[Paragraph],
    out_dir: Path,
    stem: str,
) -> None:
    """Human-readable draft brief for a law student, in spec field order."""
    para_by_no = {p.para_no: p for p in paragraphs}
    status_by_name = {r.field_name: r.status for r in results}
    lines: list[str] = []
    lines.append(f"# {brief.case_name.value or stem}")
    if brief.citation.value:
        lines.append("")
        lines.append(f"**{brief.citation.value}**")

    for name, field in brief_fields(brief):
        status = status_by_name.get(name, "null")
        label = name.replace("_", " ").title()
        lines.append("")
        lines.append(f"## {label}")
        lines.append("")
        lines.append(f"{field.value or '—'}")
        lines.append("")
        lines.append(f"**{_status_label(status)}** · paragraph [{_para_label(para_by_no, field.para_no)}]")
        if field.para_no is not None and field.para_no in para_by_no:
            lines.append("")
            lines.append(f"> {para_by_no[field.para_no].text}")

    lines.append("")
    lines.append("## Decision")
    lines.append("")
    lines.append(f"Type: {brief.decision_type} · Dissent: {'yes' if brief.dissent_present else 'no'}")
    lines.append("")
    (out_dir / f"{stem}.brief.md").write_text(
        "\n".join(lines), encoding="utf-8"
    )


def _field_pass_rates(reports: list[DocumentReport]) -> dict[str, dict]:
    """Per-field pass rate (verified + fuzzy / total) across all documents."""
    agg: dict[str, dict] = {}
    for report in reports:
        for r in report.field_results:
            bucket = agg.setdefault(
                r.field_name, {"verified": 0, "total": 0}
            )
            bucket["total"] += 1
            if r.status.startswith("verified"):
                bucket["verified"] += 1
    return {
        name: {
            "verified": b["verified"],
            "total": b["total"],
            "pass_rate": b["verified"] / b["total"],
        }
        for name, b in agg.items()
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ratio extraction spike")
    parser.add_argument("folder", type=Path, help="folder containing judgment PDFs")
    parser.add_argument("--out", type=Path, default=Path("outputs"))
    parser.add_argument("--dry-run", action="store_true", help="parse only, skip the LLM")
    args = parser.parse_args(argv)

    load_dotenv()

    client = None
    if not args.dry_run:
        try:
            client = LLMClient.from_env()
        except LlmError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    args.out.mkdir(parents=True, exist_ok=True)

    pdfs = sorted(args.folder.glob("*.pdf"))
    if not pdfs:
        print(f"No PDFs found in {args.folder}", file=sys.stderr)
        return 2

    reports: list[DocumentReport] = []
    for pdf_path in pdfs:
        print(f"--- {pdf_path.name}")
        try:
            brief, paragraphs, results, error, stats = process_pdf(pdf_path, client)
        except ScannedPdfError as exc:
            print(f"  SCANNED PDF, rejected: {exc}")
            reports.append(DocumentReport(
                file=pdf_path.name, case_name="", numbering="judgment",
                paragraph_count=0, field_results=[], verified=0, verified_fuzzy=0,
                unverified=0, null=0, total=0, pass_rate=0.0,
            ))
            continue
        except LlmError as exc:
            print(f"  LLM ERROR: {exc}")
            reports.append(DocumentReport(
                file=pdf_path.name, case_name="", numbering="judgment",
                paragraph_count=0, field_results=[], verified=0, verified_fuzzy=0,
                unverified=0, null=0, total=0, pass_rate=0.0,
            ))
            continue

        if error:
            print(f"  {error}")
        report = build_report(pdf_path, brief, paragraphs, results, stats)
        reports.append(report)

        if brief is not None:
            _write_brief_json(brief, results, report, args.out, pdf_path.stem)
            _write_brief_md(brief, results, paragraphs, args.out, pdf_path.stem)

        if stats is not None:
            tok = (
                f"tokens {stats.tokens_in}/{stats.tokens_out}"
                if stats.tokens_in is not None else "tokens n/a"
            )
            cache_note = " (cache hit)" if stats.cached else ""
            print(f"  LLM: {tok}, {stats.latency_ms} ms{cache_note}")
        pct = f"{report.pass_rate:.0%}" if report.total else "n/a"
        print(f"  paragraphs: {report.paragraph_count} ({report.numbering}-numbered)")
        pstats = report.paragraph_stats
        print(
            f"  paragraph length (words): median {pstats.get('median_words')}, "
            f"max {pstats.get('max_words')}"
        )
        if brief is not None:
            print(f"  issues: {len(brief.issues)}, obiter: {len(brief.obiter)}")
        print(
            f"  fields: {report.verified} verified, {report.verified_fuzzy} fuzzy, "
            f"{report.unverified} unverified, {report.null} null "
            f"({report.verified + report.verified_fuzzy}/{report.total} = {pct})"
        )
        for r in report.field_results:
            if not r.status.startswith("verified"):
                print(f"    AMBER {r.field_name} [{r.para_no}]: {r.status}")
        for w in report.warnings:
            print(f"    WARN {w}")

    total_verified = sum(r.verified + r.verified_fuzzy for r in reports)
    total_fields = sum(r.total for r in reports)
    overall = (total_verified / total_fields) if total_fields else 0.0
    gate = total_fields > 0 and overall >= 0.5

    summary = {
        "prompt_version": PROMPT_VERSION,
        "model": client.model if client else None,
        "overall_pass_rate": overall,
        "gate": "PASS (>= 50%)" if gate else "FAIL (< 50%)" if total_fields else "NO FIELDS CHECKED",
        "gate_threshold": 0.5,
        "field_pass_rates": _field_pass_rates(reports),
        "llm_total": {
            "tokens_in": sum(r.llm.get("tokens_in") or 0 for r in reports),
            "tokens_out": sum(r.llm.get("tokens_out") or 0 for r in reports),
            "latency_ms": sum(r.llm.get("latency_ms") or 0 for r in reports),
            "cached_calls": sum(1 for r in reports if r.llm.get("cached")),
            "calls": sum(1 for r in reports if r.llm),
        },
        "documents": [r.model_dump(mode="json") for r in reports],
    }
    (args.out / "report.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"\n=== Pass-rate report: {total_verified}/{total_fields} fields verified ({overall:.0%})")
    print("=== Per-field pass rates:")
    for name, rates in sorted(summary["field_pass_rates"].items()):
        print(f"    {name}: {rates['verified']}/{rates['total']} ({rates['pass_rate']:.0%})")
    if total_fields and not args.dry_run:
        llm = summary["llm_total"]
        print(
            f"=== LLM: {llm['calls']} call(s), {llm['cached_calls']} cached, "
            f"{llm['tokens_in']}+{llm['tokens_out']} tokens, {llm['latency_ms']} ms"
        )
    if args.dry_run:
        print("=== Dry run: parsing only, gate not evaluated")
    else:
        print(f"=== 2 Dec gate (>= 50%): {'PASS' if gate else 'FAIL'}")
    print(f"=== Full report: {args.out / 'report.json'}")
    if args.dry_run:
        return 0
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
