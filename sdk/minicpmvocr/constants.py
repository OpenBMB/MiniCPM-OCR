from __future__ import annotations

from typing import Dict, List, Set, Tuple


MODEL_NAME = "PP-DocLayoutV4"
V3_MODEL_NAME = "PP-DocLayoutV3"


PX_LABELS: List[str] = [
    "abstract", "algorithm", "aside_text", "chart", "content",
    "display_formula", "doc_title", "figure_title", "footer",
    "footer_image", "footnote", "formula_number", "header",
    "header_image", "image", "inline_formula", "number",
    "paragraph_title", "reference", "reference_content", "seal",
    "table", "text", "vertical_text", "vision_footnote",
]


# Official PaddleOCR-VL-1.8.yaml layout_merge_bboxes_mode for PP-DocLayoutV4 (25 classes).
MERGE_BBOXES_MODE: Dict[int, str] = {
    0: "union",   # abstract
    1: "union",   # algorithm
    2: "union",   # aside_text
    3: "large",   # chart
    4: "union",   # content
    5: "large",   # display_formula
    6: "large",   # doc_title
    7: "union",   # figure_title
    8: "union",   # footer
    9: "union",   # footer_image
    10: "union",  # footnote
    11: "union",  # formula_number
    12: "union",  # header
    13: "union",  # header_image
    14: "union",  # image
    15: "large",  # inline_formula
    16: "union",  # number
    17: "large",  # paragraph_title
    18: "union",  # reference
    19: "union",  # reference_content
    20: "union",  # seal
    21: "union",  # table
    22: "union",  # text
    23: "union",  # vertical_text
    24: "union",  # vision_footnote
}


NON_MERGE_LABELS: List[str] = [
    "image", "header_image", "footer_image", "chart", "seal", "table",
]


LAYOUT_SHAPE_MODE = "auto"
LAYOUT_SHAPE_MODES: Tuple[str, ...] = ("auto", "quad", "poly", "rect")
LAYOUT_UNCLIP_RATIO: List[float] = [1.0, 1.0]
LAYOUT_DEFORM_CONF_THRESH = 0.9
LAYOUT_DEFORM_MIN_ROLL = 2.0
LAYOUT_DEFORM_MIN_SHEAR = 2.0
LAYOUT_DEFORM_MIN_KEYSTONE = 2.0


IMAGE_LABELS: Tuple[str, ...] = ("image", "header_image", "footer_image")


PARAMS_FILENAME = "inference.pdiparams"
CONFIG_FILENAME = "inference.yml"


SUPPORTED_IMAGE_SUFFIXES: Set[str] = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff",
}
SUPPORTED_INPUT_SUFFIXES: Set[str] = SUPPORTED_IMAGE_SUFFIXES | {".pdf"}


OTSL_LABELS: Set[str] = {"table", "chart"}


PDF_RENDER_ZOOM = 2.0


PDF_RENDER_PAGES_PER_JOB = 16

# Front-first rendering hands pages over while later ones still render, so its
# jobs are small. It also keeps to few processes: each one takes about a second
# to start, and two already render far faster than pages are recognized.
PDF_RENDER_PAGES_PER_EARLY_JOB = 2
PDF_RENDER_EARLY_WORKERS = 2
