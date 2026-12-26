"""Generate synthetic 2-column PDF fixture for B7 testing."""

from pathlib import Path
import fitz

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "b7_multicolumn.pdf"


def main() -> None:
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)

    # Title spanning full width
    page.insert_text((50, 55), "Quarterly Benchmark Report (B7 Multi-Column)", fontsize=16)

    # Left column (x: 50..280)
    left_lines = [
        "LEFT_COL_START",
        "Rafiyev v. Mukasey, 536 F.3d 123",
        "(2d Cir. 2008) held that the agency",
        "must consider the totality of the",
        "evidence when reviewing claims.",
        "LEFT_COL_END",
    ]
    y = 100
    for line in left_lines:
        page.insert_text((50, y), line, fontsize=11)
        y += 20

    # Right column (x: 320..560)
    right_lines = [
        "RIGHT_COL_START",
        "Throughput reached 10,000 jobs/day",
        "with measured p95 latency of 6.4 ms",
        "and peak RSS memory of 48 MB on",
        "a single 2-vCPU worker node.",
        "RIGHT_COL_END",
    ]
    y = 100
    for line in right_lines:
        page.insert_text((320, y), line, fontsize=11)
        y += 20

    # Simple bordered table below columns (y: 260..340)
    x0, y0, col_w, row_h = 50, 270, 170, 26
    rows = [
        ["Backend", "P95 Latency", "Memory"],
        ["SQLite", "11.8 ms", "48 MB"],
        ["Redis", "6.4 ms", "62 MB"],
    ]
    for r_idx, row in enumerate(rows):
        for c_idx, cell in enumerate(row):
            rect = fitz.Rect(
                x0 + c_idx * col_w,
                y0 + r_idx * row_h,
                x0 + (c_idx + 1) * col_w,
                y0 + (r_idx + 1) * row_h,
            )
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 8, rect.y0 + 17), cell, fontsize=10)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(OUT))
    doc.close()
    print(f"Wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
