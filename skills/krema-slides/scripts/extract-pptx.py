#!/usr/bin/env python3
"""
Extract all content from a PowerPoint file (.pptx).
Returns a JSON structure with slides, text, and images.

Usage:
    python extract-pptx.py <input.pptx> [output_dir]

Requires: pip install python-pptx
"""

import json
import os
import sys
from pptx import Presentation


def iter_shapes(shapes):
    """Yield every shape, descending into grouped shapes (shape_type 6)."""
    for shape in shapes:
        if shape.shape_type == 6:  # Group type
            yield from iter_shapes(shape.shapes)
        else:
            yield shape


def chart_data(chart):
    """Chart type, title and series values, so the deck can redraw the chart."""
    plot = chart.plots[0] if len(chart.plots) else None
    return {
        "type": "chart",
        "chart_type": str(chart.chart_type),
        "title": chart.chart_title.text_frame.text if chart.has_title else "",
        "categories": [str(c) for c in plot.categories] if plot is not None else [],
        "series": [
            {"name": s.name, "values": list(s.values)}
            for p in chart.plots
            for s in p.series
        ],
    }


def extract_pptx(file_path, output_dir="."):
    """
    Extract all content from a PowerPoint file.
    Returns a list of slide data dicts with text, images, and notes.
    """
    prs = Presentation(file_path)
    slides_data = []

    # Create assets directory for extracted images
    assets_dir = os.path.join(output_dir, "assets")
    os.makedirs(assets_dir, exist_ok=True)

    for slide_num, slide in enumerate(prs.slides):
        slide_data = {
            "number": slide_num + 1,
            "title": "",
            "content": [],
            "images": [],
            "notes": "",
        }

        title_shape = slide.shapes.title
        for shape in iter_shapes(slide.shapes):
            # Extract text content
            if shape.has_text_frame:
                if title_shape is not None and shape.shape_id == title_shape.shape_id:
                    slide_data["title"] = shape.text
                else:
                    slide_data["content"].append(
                        {"type": "text", "content": shape.text}
                    )

            # Extract tables as rows of cell text
            if getattr(shape, "has_table", False) and shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                slide_data["content"].append({"type": "table", "rows": rows})

            # Extract charts as their data
            if getattr(shape, "has_chart", False) and shape.has_chart:
                slide_data["content"].append(chart_data(shape.chart))

            # Extract images
            if shape.shape_type == 13:  # Picture type
                image = shape.image
                image_bytes = image.blob
                image_ext = image.ext
                image_name = f"slide{slide_num + 1}_img{len(slide_data['images']) + 1}.{image_ext}"
                image_path = os.path.join(assets_dir, image_name)

                with open(image_path, "wb") as f:
                    f.write(image_bytes)

                slide_data["images"].append(
                    {
                        "path": f"assets/{image_name}",
                        "width": shape.width,
                        "height": shape.height,
                    }
                )

        # Extract speaker notes
        if slide.has_notes_slide:
            notes_frame = slide.notes_slide.notes_text_frame
            slide_data["notes"] = notes_frame.text

        slides_data.append(slide_data)

    return slides_data


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python extract-pptx.py <input.pptx> [output_dir]")
        sys.exit(1)

    input_file = sys.argv[1]
    output_dir = sys.argv[2] if len(sys.argv) > 2 else "."

    slides = extract_pptx(input_file, output_dir)

    # Write extracted data as JSON
    output_path = os.path.join(output_dir, "extracted-slides.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(slides, f, indent=2, ensure_ascii=False)

    # A Windows console may not be UTF-8; the summary must not fail after the JSON is written
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    print(f"Extracted {len(slides)} slides to {output_path}")
    for s in slides:
        img_count = len(s["images"])
        print(f"  Slide {s['number']}: {s['title'] or '(no title)'} — {img_count} image(s)")
