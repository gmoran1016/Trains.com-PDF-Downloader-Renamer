"""Measure repeat verification on a private, synthetic 240-issue archive."""
import gc
import os
from pathlib import Path
import sys
import tempfile
import time
import tracemalloc


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="trains-benchmark-") as root:
        os.environ["TRAINS_DATA_DIR"] = str(Path(root) / "state")
        import trains_app as app
        import pypdf

        library = Path(root) / "library"
        library.mkdir()
        for year in range(2000, 2020):
            for month in range(1, 13):
                writer = pypdf.PdfWriter()
                for _ in range(12):
                    writer.add_blank_page(width=612, height=792)
                writer.add_metadata({"/Title": f"Issue {year}-{month}"})
                writer.write(str(library / f"MRR-{year}-{month:02}.pdf"))

        coverage = None
        for label, expected in (("initial", 0), ("repeat", 240)):
            gc.collect()
            tracemalloc.start()
            start = time.perf_counter()
            result = app.organize_pdfs(library, library, mode="scan")
            elapsed = time.perf_counter() - start
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            assert result.scan_complete and result.cached == expected and len(result.inventory) == 240
            assert len(result.coverage) == 20 and all(not row["missing"] for row in result.coverage)
            if coverage is not None:
                assert result.coverage == coverage
            coverage = result.coverage
            print(f"{label} {elapsed:.2f}s, {peak / 1048576:.2f} MiB peak traced Python allocations, {result.cached} cached")
        import logging
        logging.shutdown()


if __name__ == "__main__":
    main()
