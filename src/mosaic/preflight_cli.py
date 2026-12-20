"""CLI for read-only ChatGPT export archive preflight."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from mosaic.importers.preflight import (
    ArchivePreflightError,
    PreflightLimits,
    scan_chatgpt_archive,
)


def _mib(value: int) -> str:
    return f"{value / (1024 * 1024):,.2f} MiB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mosaic-preflight",
        description=(
            "Inspect a ChatGPT export ZIP without extracting files or importing data. "
            "The optional --hash-assets flag reads every .dat attachment incrementally."
        ),
    )
    parser.add_argument("archive", type=Path, help="Path to the ChatGPT export ZIP")
    parser.add_argument(
        "--hash-assets",
        action="store_true",
        help="Stream SHA-256 hashing over all .dat attachments to identify exact duplicates.",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        help="Optional local JSON report path. The report includes archive entry names and original filenames.",
    )
    parser.add_argument(
        "--max-archive-gib",
        type=float,
        default=2.0,
        help="Maximum total uncompressed archive size in GiB (default: 2).",
    )
    args = parser.parse_args(argv)

    if args.max_archive_gib <= 0:
        parser.error("--max-archive-gib must be greater than zero")

    limits = PreflightLimits(
        max_total_uncompressed_bytes=int(args.max_archive_gib * 1024 * 1024 * 1024)
    )
    try:
        report = scan_chatgpt_archive(
            args.archive, limits=limits, hash_assets=args.hash_assets
        )
    except ArchivePreflightError as exc:
        print(f"Preflight rejected: {exc}", file=sys.stderr)
        return 2

    print(f"Archive: {report.archive_name}")
    print(f"ZIP entries: {report.zip_entry_count:,}")
    print(f"Compressed entry bytes: {_mib(report.compressed_entry_bytes)}")
    print(f"Uncompressed entry bytes: {_mib(report.uncompressed_entry_bytes)}")
    print(
        f"Conversations: {report.conversation_count:,} "
        f"({report.unique_conversation_ids:,} unique IDs)"
    )
    print(f"Messages: {report.message_count:,} ({report.unique_message_ids:,} unique IDs)")
    print(f"Conversation JSON files: {len(report.conversation_files)}")
    for item in report.conversation_files:
        print(
            f"  {item.archive_path}: {item.conversation_count:,} conversations, "
            f"{item.message_count:,} messages"
        )
    print(
        f"Attachments: {report.dat_asset_count:,} "
        f"({report.mapped_asset_count:,} mapped, {report.unmapped_asset_count:,} unmapped)"
    )
    print(f"Library metadata records: {report.library_record_count:,}")
    print(
        "Attachment relationships: "
        f"{report.relationships.thread_ids_matching_conversations}/"
        f"{report.relationships.records_with_thread_id} thread IDs matched; "
        f"{report.relationships.message_ids_matching_messages}/"
        f"{report.relationships.records_with_message_id} message IDs matched"
    )
    if report.asset_extension_counts:
        print("Mapped attachment types:")
        for extension, count in sorted(
            report.asset_extension_counts.items(), key=lambda pair: (-pair[1], pair[0])
        ):
            print(f"  {extension}: {count}")
    if args.hash_assets:
        print(f"Exact duplicate groups: {len(report.duplicate_asset_groups)}")
        for group in report.duplicate_asset_groups:
            print(f"  {len(group.archive_paths)} copies, {_mib(group.size_bytes)} each")
    else:
        print("Exact duplicate detection: not run (pass --hash-assets to enable)")
    for issue in report.issues:
        print(f"{issue.severity.upper()} [{issue.code}]: {issue.message}")

    if args.json_out:
        output = args.json_out.expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"Local JSON report written: {output}")

    print(f"Safe to continue to the next stage: {'yes' if report.safe_to_continue else 'no'}")
    return 0 if report.safe_to_continue else 2


if __name__ == "__main__":
    raise SystemExit(main())
