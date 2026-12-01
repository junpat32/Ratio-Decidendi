"""CLI: run the Prove-phase spike over a folder of judgment PDFs.

Usage:
    python -m ratio.cli samples/

For each PDF: parse into paragraphs, extract a draft brief via the LLM,
quote-check every field, and write outputs/<stem>.brief.json plus a
pass-rate report (outputs/report.json and a summary to stdout).
Exit code 0 if the overall pass rate is >= 50% (the 2 Dec gate), else 1.
"""

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv

from ratio.llm import LLMClient, LlmError, PROMPT_VERSION
from ratio.parse import Paragraph, ScannedPdfError, parse_pdf
from ratio.schema import Brief, DocumentReport
from ratio.verify import brief_fields, verify_brief


def process_pdf(pdf_path: Path, client: LLMClient | None) -> tuple[Brief | None, list[Paragraph], list, str | None]:
    """Returns (brief, paragraphs, verify_results, error_message)."""
    paragraphs = parse_pdf(str(pdf_path))
    if not paragraphs:
        return None, paragraphs, [], "no paragraphs extracted"
    if client is None:  # dry run: parse only, skip the LLM
        return None, paragraphs, [], None
    brief = client.extract_brief(paragraphs)
    results = verify_brief(brief, paragraphs)
    return brief, paragraphs, results, None


def build_report(pdf_path: Path, brief: Brief | None, paragraphs: list[Paragraph], results: list) -> DocumentReport:
    verified = sum(1 for r in results if r.status.startswith("verified"))
    total = len(results)
    return DocumentReport(
        file=pdf_path.name,
        case_name=brief.case_name.value if brief else "",
        numbering=paragraphs[0].numbering if paragraphs else "app",
        paragraph_count=len(paragraphs),
        field_results=results,
        verified=verified,
        total=total,
        pass_rate=(verified / total) if total else 0.0,
    )


def _write_brief(brief: Brief, results: list, report: DocumentReport, out_dir: Path, stem: str) -> None:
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
            brief, paragraphs, results, error = process_pdf(pdf_path, client)
        except ScannedPdfError as exc:
            print(f"  SCANNED PDF, rejected: {exc}")
            reports.append(DocumentReport(
                file=pdf_path.name, case_name="", numbering="judgment",
                paragraph_count=0, field_results=[], verified=0, total=0, pass_rate=0.0,
            ))
            continue
        except LlmError as exc:
            print(f"  LLM ERROR: {exc}")
            reports.append(DocumentReport(
                file=pdf_path.name, case_name="", numbering="judgment",
                paragraph_count=0, field_results=[], verified=0, total=0, pass_rate=0.0,
            ))
            continue

        if error:
            print(f"  {error}")
        report = build_report(pdf_path, brief, paragraphs, results)
        reports.append(report)

        if brief is not None:
            _write_brief(brief, results, report, args.out, pdf_path.stem)

        pct = f"{report.pass_rate:.0%}" if report.total else "n/a"
        print(f"  paragraphs: {report.paragraph_count} ({report.numbering}-numbered)")
        print(f"  fields verified: {report.verified}/{report.total} ({pct})")
        for r in report.field_results:
            if not r.status.startswith("verified"):
                print(f"    AMBER {r.field_name} [{r.para_no}]: {r.status}")

    total_verified = sum(r.verified for r in reports)
    total_fields = sum(r.total for r in reports)
    overall = (total_verified / total_fields) if total_fields else 0.0
    gate = total_fields > 0 and overall >= 0.5

    summary = {
        "overall_pass_rate": overall,
        "gate": "PASS (>= 50%)" if gate else "FAIL (< 50%)" if total_fields else "NO FIELDS CHECKED",
        "gate_threshold": 0.5,
        "documents": [r.model_dump(mode="json") for r in reports],
    }
    (args.out / "report.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"\n=== Pass-rate report: {total_verified}/{total_fields} fields verified ({overall:.0%})")
    if args.dry_run:
        print("=== Dry run: parsing only, gate not evaluated")
        print(f"=== Full report: {args.out / 'report.json'}")
        return 0
    print(f"=== 2 Dec gate (>= 50%): {'PASS' if gate else 'FAIL'}")
    print(f"=== Full report: {args.out / 'report.json'}")
    return 0 if gate else 1


if __name__ == "__main__":
    sys.exit(main())
