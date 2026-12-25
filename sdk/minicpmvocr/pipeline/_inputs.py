from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, List

from PIL import Image

from ._sources import image_document_scope, write_sources
from ..constants import (
    PDF_RENDER_EARLY_WORKERS,
    PDF_RENDER_PAGES_PER_EARLY_JOB,
    PDF_RENDER_PAGES_PER_JOB,
    PDF_RENDER_ZOOM,
    SUPPORTED_IMAGE_SUFFIXES,
    SUPPORTED_INPUT_SUFFIXES,
)


def _mode_limit(cfg: Dict) -> int:
    input_limit = int(cfg["input"].get("limit") or 0)
    if input_limit > 0:
        return input_limit
    mode = cfg["run"]["mode"]
    if mode == "smoke_1page":
        return 1
    if mode == "pipeline_30pages":
        return 30
    return 0


def _load_manifest_filter(manifest_path: str) -> set[str]:
    if not manifest_path:
        return set()
    names = set()
    with Path(manifest_path).open("r", encoding="utf-8") as f:
        for line in f:
            val = line.strip()
            if not val or val.startswith("#"):
                continue
            names.add(Path(val).stem)
            names.add(Path(val).name)
            names.add(val)
    return names


def _match_manifest(path: Path, selected: set[str]) -> bool:
    if not selected:
        return True
    return path.stem in selected or path.name in selected or str(path) in selected


def _collect_raw_inputs(cfg: Dict) -> List[Path]:
    selected = _load_manifest_filter(cfg["input"].get("manifest", ""))
    paths: List[Path] = []
    seen = set()

    # An explicit list keeps the caller's order; single files and directories follow.
    for item in cfg["input"].get("file_paths") or []:
        p = Path(item)
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_INPUT_SUFFIXES:
            continue
        rp = str(p.resolve())
        if rp in seen:
            continue
        seen.add(rp)
        paths.append(p)

    file_path = cfg["input"].get("file_path", "")
    if file_path:
        p = Path(file_path)
        if p.is_file() and p.suffix.lower() in SUPPORTED_INPUT_SUFFIXES:
            rp = str(p.resolve())
            if rp not in seen:
                seen.add(rp)
                paths.append(p)

    image_dir = cfg["input"].get("image_dir", "")
    if image_dir:
        root = Path(image_dir)
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
                continue
            rp = str(p.resolve())
            if rp in seen:
                continue
            if not _match_manifest(p, selected):
                continue
            seen.add(rp)
            paths.append(p)

    files_dir = cfg["input"].get("files_dir", "")
    if files_dir:
        root = Path(files_dir)
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in SUPPORTED_INPUT_SUFFIXES:
                continue
            rp = str(p.resolve())
            if rp in seen:
                continue
            if not _match_manifest(p, selected):
                continue
            seen.add(rp)
            paths.append(p)

    return paths


def _render_pdf_chunk(args):

    pdf_path, first, last = args
    import fitz

    out = []
    doc = fitz.open(pdf_path)
    try:
        for index in range(first, last):
            page = doc.load_page(index)
            pix = page.get_pixmap(matrix=fitz.Matrix(PDF_RENDER_ZOOM, PDF_RENDER_ZOOM), alpha=False)
            out.append((index, pix.width, pix.height, pix.samples))
    finally:
        doc.close()
    return out


def _render_pdf_pages(pdf_pages: Dict[Path, int], workers: int, front_first: bool = False) -> Dict[tuple, tuple]:
    """Render the selected prefix of each PDF: {(path, page): (width, height, samples)}.

    ``front_first`` returns at once with {(path, page): (future, position in its
    result)} instead: the jobs run in page order in the background, so the first
    pages can be used while the later ones are still rendering. The very first
    job is left out, for the caller to render on the spot: those pages are then
    ready before any background process has started.
    """
    pages_per_job = PDF_RENDER_PAGES_PER_EARLY_JOB if front_first else PDF_RENDER_PAGES_PER_JOB
    jobs = []
    for path, page_count in pdf_pages.items():
        for first in range(0, page_count, pages_per_job):
            jobs.append((str(path), first, min(first + pages_per_job, page_count)))

    if not jobs:
        return {}

    chunks = []
    import concurrent.futures as cf
    import multiprocessing
    import os


    if front_first:
        jobs = jobs[1:]
        if not jobs:
            return {}
        if workers <= 0:
            workers = PDF_RENDER_EARLY_WORKERS
        pool = cf.ProcessPoolExecutor(
            max_workers=max(1, min(workers, len(jobs))),
            mp_context=multiprocessing.get_context("spawn"),
        )
        futures = [pool.submit(_render_pdf_chunk, job) for job in jobs]
        # Not waited for: the jobs already submitted still run, in the order submitted.
        pool.shutdown(wait=False)
        return {
            (source, index): (future, index - first)
            for (source, first, last), future in zip(jobs, futures)
            for index in range(first, last)
        }

    if workers <= 0:
        workers = min(16, os.cpu_count() or 1)
    workers = max(1, min(workers, len(jobs)))

    if workers <= 1:
        chunks = [_render_pdf_chunk(job) for job in jobs]
    else:


        ctx = multiprocessing.get_context("spawn")
        with cf.ProcessPoolExecutor(max_workers=workers, mp_context=ctx) as pool:
            chunks = list(pool.map(_render_pdf_chunk, jobs))

    rendered: Dict[tuple, tuple] = {}
    for job, chunk in zip(jobs, chunks):
        source = job[0]
        for index, width, height, samples in chunk:
            rendered[(source, index)] = (width, height, samples)
    return rendered


def _iter_source_pages(cfg: Dict, runtime_intermediate: Path, front_first: bool = False) -> List[Dict]:
    """Every page of the run, in input order.

    A rendered PDF page carries ``image_bytes``. With ``front_first`` this
    returns before PDF rendering is over and such a page carries
    ``image_future`` instead; ``_open_page_image`` waits for it, and a rendering
    error is raised there, for that page, rather than here.
    """
    try:
        import fitz
    except Exception:
        fitz = None


    render_workers_cfg = int((cfg.get("pipeline") or {}).get("render_workers", -1) or -1)

    source_files = _collect_raw_inputs(cfg)
    page_entries: List[Dict] = []
    # Which input file each page entry came from, parallel to page_entries.
    page_sources: List[int] = []

    # Budget in source order before scheduling any rendering. Standalone images
    # consume a page too; once the requested prefix is full, leave later PDFs unopened.
    limit = _mode_limit(cfg)
    selected = []
    pdf_pages = {}
    remaining = limit
    for path in source_files:
        if limit and remaining == 0:
            break
        count = 1
        if path.suffix.lower() == ".pdf":
            if fitz is None:
                raise RuntimeError("PDF input requires PyMuPDF (fitz); install it in current environment.")
            with fitz.open(path) as doc:
                count = min(doc.page_count, remaining) if limit else doc.page_count
            pdf_pages[path] = count
        selected.append(path)
        if limit:
            remaining -= count

    if pdf_pages and render_workers_cfg != 1:
        _t0 = time.time()
        rendered = _render_pdf_pages(pdf_pages, render_workers_cfg, front_first)
        _render_sec = time.time() - _t0
        _render_workers = render_workers_cfg
    else:
        rendered = {}
        _render_sec = 0.0
        _render_workers = 1

    for index, path in enumerate(selected):
        suffix = path.suffix.lower()
        if suffix in SUPPORTED_IMAGE_SUFFIXES:
            page_entries.append(
                {
                    "image_id": path.stem,
                    "source_type": "image",
                    "source_path": str(path),
                    "page_index": None,
                    "image_path": str(path),
                }
            )
            page_sources.append(index)
            continue

        if suffix == ".pdf":
            for idx in range(pdf_pages[path]):
                image_id = f"{path.stem}_page_{idx + 1:03d}"
                hit = rendered.get((str(path), idx))
                if hit is not None and len(hit) == 2:
                    page_entries.append(
                        {
                            "image_id": image_id,
                            "source_type": "pdf",
                            "source_path": str(path),
                            "page_index": idx,
                            "image_path": "",
                            "image_future": hit,
                        }
                    )
                    page_sources.append(index)
                    continue
                if hit is not None:
                    width, height, samples = hit
                    page_entries.append(
                        {
                            "image_id": image_id,
                            "source_type": "pdf",
                            "source_path": str(path),
                            "page_index": idx,
                            "image_path": "",
                            "image_size": (width, height),
                            "image_bytes": samples,
                        }
                    )
                    page_sources.append(index)
                    continue


                doc = fitz.open(path)
                try:
                    page = doc.load_page(idx)
                    pix = page.get_pixmap(matrix=fitz.Matrix(PDF_RENDER_ZOOM, PDF_RENDER_ZOOM), alpha=False)
                finally:
                    doc.close()


                page_entries.append(
                    {
                        "image_id": image_id,
                        "source_type": "pdf",
                        "source_path": str(path),
                        "page_index": idx,
                        "image_path": "",
                        "image_size": (pix.width, pix.height),
                        "image_bytes": pix.samples,
                    }
                )
                page_sources.append(index)
            continue

    meta = cfg.setdefault("_meta", {})
    meta["render_sec"] = round(_render_sec, 6)
    meta["render_workers"] = _render_workers
    if pdf_pages and render_workers_cfg != 1:
        # Rendering still under way: the last job to finish leaves the time the whole took.
        def _note_render_sec(_future, started=_t0):
            meta["render_sec"] = round(time.time() - started, 6)

        for future in {hit[0] for hit in rendered.values() if len(hit) == 2}:
            future.add_done_callback(_note_render_sec)

    used = set()
    for item in page_entries:
        base = item["image_id"]
        name = base
        seq = 2
        while name in used:
            name = f"{base}_{seq}"
            seq += 1
        used.add(name)
        item["image_id"] = name

    by_source: Dict[int, List[str]] = {}
    for item, index in zip(page_entries, page_sources):
        by_source.setdefault(index, []).append(item["image_id"])
    manifest = [
        {
            "source_type": "pdf" if selected[index].suffix.lower() == ".pdf" else "image",
            "source_path": str(selected[index]),
            "page_count": len(image_ids),
            "image_ids": image_ids,
        }
        for index, image_ids in sorted(by_source.items())
    ]
    write_sources(runtime_intermediate.parent, manifest, image_document_scope(None, cfg))

    return page_entries


def _open_page_image(entry: Dict) -> Image.Image:

    pending = entry.get("image_future")
    if pending is not None:
        future, position = pending
        _index, width, height, samples = future.result()[position]
        return Image.frombytes("RGB", [width, height], samples)
    buf = entry.get("image_bytes")
    if buf:
        width, height = entry["image_size"]
        return Image.frombytes("RGB", [width, height], buf)
    return Image.open(entry["image_path"]).convert("RGB")
