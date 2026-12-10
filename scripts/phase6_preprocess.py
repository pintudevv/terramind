#!/usr/bin/env python3
"""Phase 6: Geospatial Preprocessing and Temporal Alignment.

Main entry point for Phase 6 preprocessing pipeline.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from terramind.preprocessing.output import (
    generate_phase6_report,
    validate_phase6_output,
)

log = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Phase 6: Geospatial Preprocessing and Temporal Alignment"
    )
    parser.add_argument(
        "--raw-root",
        type=Path,
        default=None,
        help="Raw data root directory (default: from configs/data.yaml)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Output directory (default: data/processed/phase6)",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Only validate existing output, do not process",
    )
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Only generate report from existing output",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose logging",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    raw_root = args.raw_root
    output_dir = args.output_dir or Path("data/processed/phase6")

    try:
        if args.validate_only:
            log.info("Running validation only")
            validation = validate_phase6_output(output_dir)
            print(f"Validation: {validation}")
            return 0 if all(v.get("valid") for v in validation.values() if v.get("exists")) else 1

        if args.report_only:
            log.info("Generating report from existing output")
            validation = validate_phase6_output(output_dir)
            # Create minimal output object for report
            from types import SimpleNamespace

            output = SimpleNamespace(
                target_grid=None,
                modis_composites=[],
                smap_granules=[],
                temporal_alignment={},
                boundary_mask=None,
                qa_policy=None,
                processing_metadata={},
            )
            generate_phase6_report(output, validation, Path("reports/phase6/phase6_report.md"))
            return 0

        # Full processing
        log.info("Starting Phase 6 preprocessing pipeline")
        log.info(f"Raw root: {raw_root or 'default'}")
        log.info(f"Output dir: {output_dir}")

        from terramind.preprocessing.output import create_analysis_ready_dataset

        output = create_analysis_ready_dataset(
            raw_root=raw_root,
            output_dir=output_dir,
        )

        # Validate
        validation = validate_phase6_output(output_dir)
        log.info(f"Validation: {validation}")

        # Generate report
        generate_phase6_report(
            output,
            validation,
            Path("reports/phase6/phase6_report.md"),
        )

        # Check if all validations passed
        all_valid = all(v.get("valid", False) for v in validation.values() if v.get("exists"))
        if not all_valid:
            log.warning("Some validation checks failed")
            return 1

        log.info("Phase 6 completed successfully")
        return 0

    except Exception:
        log.exception("Phase 6 processing failed")
        return 1


if __name__ == "__main__":
    import sys

    sys.exit(main())
