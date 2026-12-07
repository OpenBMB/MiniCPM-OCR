from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Sequence

import numpy as np

from .base import BaseLayoutDetector, LayoutError, polygon_to_list
from ..constants import (
    CONFIG_FILENAME,
    LAYOUT_DEFORM_CONF_THRESH,
    LAYOUT_DEFORM_MIN_KEYSTONE,
    LAYOUT_DEFORM_MIN_ROLL,
    LAYOUT_DEFORM_MIN_SHEAR,
    LAYOUT_SHAPE_MODE,
    LAYOUT_SHAPE_MODES,
    LAYOUT_UNCLIP_RATIO,
    MERGE_BBOXES_MODE,
    MODEL_NAME,
    NON_MERGE_LABELS,
    PARAMS_FILENAME,
)

V4_MODEL_NAME = MODEL_NAME
V4_MERGE_BBOXES_MODE: Dict[int, str] = dict(MERGE_BBOXES_MODE)
V4_UNCLIP_RATIO: List[float] = list(LAYOUT_UNCLIP_RATIO)


def read_model_name(model_dir: str) -> str:
    '`Global.model_name` from the Paddle inference dir\'s inference.yml ("" if absent).'
    path = Path(model_dir) / CONFIG_FILENAME
    if not path.is_file():
        return ""
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return str((data.get("Global") or {}).get("model_name") or "").strip()
    except Exception:
        return ""


def check_model_is_v4(model_dir: str, configured_name: str = "") -> None:
    "Refuse anything but PP-DocLayoutV4."
    for source, name in (("layout.model_name", configured_name), (CONFIG_FILENAME, read_model_name(model_dir))):
        name = str(name or "").strip()
        if name and name != V4_MODEL_NAME:
            raise ValueError(
                "layout provider ppdoclayout4_paddlex only supports %s, but %s says %r (model_dir=%s)"
                % (V4_MODEL_NAME, source, name, model_dir)
            )


def to_paddle_device(device: str) -> str:
    "Translate the SDK's torch-style `layout.device` into PaddleX notation."
    device = str(device or "").strip().lower()
    if not device or device.startswith("cpu"):
        return "cpu"
    if device.startswith(("cuda", "gpu")):
        _, _, index = device.partition(":")
        return "gpu:%s" % (index if index.isdigit() else "0")
    return device


def _validate_unclip_ratio(value) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        raise ValueError("layout.unclip_ratio must be a float, [w, h] pair, dict, or null; got %r" % (value,))
    if isinstance(value, (int, float)):
        if float(value) <= 0:
            raise ValueError("layout.unclip_ratio must be > 0, got %r" % (value,))
        return
    if isinstance(value, (list, tuple)):
        if len(value) != 2 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or float(v) <= 0 for v in value):
            raise ValueError("layout.unclip_ratio list must be two positive numbers [w, h], got %r" % (value,))
        return
    if isinstance(value, dict):
        return
    raise ValueError("layout.unclip_ratio must be a float, [w, h] pair, dict, or null; got %r" % (value,))


class PPDocLayoutV4PaddleXDetector(BaseLayoutDetector):
    """PP-DocLayoutV4 through PaddleX 3.8+, with official PaddleOCR-VL-1.8 defaults:
    threshold=0.3, layout_nms=True, layout_unclip_ratio=[1.0, 1.0], 25-class
    layout_merge_bboxes_mode, layout_shape_mode='auto' (quad-masked cropping),
    optional page deformation rectification (use_layout_deform=False by default,
    conf_thresh=0.9, min_roll/min_shear/min_keystone=2.0), optional display
    formula row splitting (split_formula=False), and cross-column block merging.
    """

    name = "ppdoclayout4_paddlex"

    def __init__(self, config: Dict):
        super().__init__(config)
        self._layout_shape_mode = str(self.config.get("shape_mode", LAYOUT_SHAPE_MODE) or LAYOUT_SHAPE_MODE)
        self._use_layout_deform = bool(self.config.get("use_layout_deform", False))
        self._deform_conf_thresh = float(self.config.get("deform_conf_thresh", LAYOUT_DEFORM_CONF_THRESH))
        self._deform_min_roll = float(self.config.get("deform_min_roll", LAYOUT_DEFORM_MIN_ROLL))
        self._deform_min_shear = float(self.config.get("deform_min_shear", LAYOUT_DEFORM_MIN_SHEAR))
        self._deform_min_keystone = float(self.config.get("deform_min_keystone", LAYOUT_DEFORM_MIN_KEYSTONE))
        self._split_formula = self.config.get("split_formula", None)

    def _start(self) -> None:
        try:
            from paddlex import create_model
            from paddlex.inference.pipelines.components.common.crop_image_regions import CropByBoxes
            from paddlex.inference.pipelines.components.common.page_rectify import plan_page_correction
            from paddlex.inference.pipelines.paddleocr_vl.utils import filter_overlap_boxes, merge_blocks
        except Exception as e:
            raise LayoutError(
                "provider ppdoclayout4_paddlex requires paddlepaddle + paddlex>=3.8.0 "
                "(pip install '.[layout]', paddlepaddle-gpu from Paddle's own index). Original error: %s" % e
            ) from e

        self.device = to_paddle_device(self.config.get("device", "cpu"))
        self._model_dir = str(self.config.get("model_dir", "") or "")
        check_model_is_v4(self._model_dir, self.config.get("model_name", ""))

        unclip_ratio = self.config.get("unclip_ratio", list(V4_UNCLIP_RATIO))
        model_kwargs = dict(
            model_name=V4_MODEL_NAME,
            model_dir=self._model_dir,
            device=self.device,
            threshold=float(self.config.get("threshold", 0.3)),
            layout_nms=bool(self.config.get("nms", True)),
            layout_unclip_ratio=unclip_ratio,
            layout_merge_bboxes_mode=dict(V4_MERGE_BBOXES_MODE),
        )
        if self._split_formula is not None:
            model_kwargs["layout_split_formula"] = bool(self._split_formula)

        self._model = create_model(**model_kwargs)
        self._crop_by_boxes = CropByBoxes()
        self._filter_overlap_boxes = filter_overlap_boxes
        self._merge_blocks = merge_blocks
        self._plan_page_correction = plan_page_correction

    def detect(self, images: Sequence) -> List[List[Dict]]:
        return [self._detect_one(image) for image in images]

    def _detect_one(self, image) -> List[Dict]:
        # PaddleX reads ndarray input as BGR and converts to RGB internally.
        bgr = np.ascontiguousarray(np.asarray(image.convert("RGB"))[:, :, ::-1])
        results = list(
            self._model.predict(
                bgr,
                batch_size=1,
                layout_shape_mode=self._layout_shape_mode,
                filter_overlap_boxes=False,
            )
        )
        res = results[0] if results else {}
        boxes = list(res.get("boxes", []))
        raw_warp = res.get("warp_params")
        warp_params = [float(v) for v in raw_warp] if raw_warp is not None else None
        out: List[Dict] = []
        for index, box in enumerate(boxes):
            quad = polygon_to_list(box.get("quad"))
            polygon = polygon_to_list(box.get("polygon_points")) or quad
            item = {
                "index": index,
                "label": str(box["label"]),
                "class_id": int(box["cls_id"]),
                "score": float(box["score"]),
                "bbox": [float(v) for v in box["coordinate"]],
                "polygon": polygon,
                "quad": quad,
            }
            if warp_params is not None:
                item["_warp_params"] = warp_params
            out.append(item)
        return out

    def crop(self, image, detections: Sequence[Dict]) -> List[Dict]:
        if not detections:
            return []
        rgb = np.asarray(image.convert("RGB"))
        warp_params = detections[0].get("_warp_params")
        correction = None
        if self._use_layout_deform and warp_params is not None:
            correction = self._plan_page_correction(
                rgb.shape,
                warp_params,
                conf_thresh=self._deform_conf_thresh,
                min_roll=self._deform_min_roll,
                min_shear=self._deform_min_shear,
                min_keystone=self._deform_min_keystone,
            )

        boxes = []
        for d in detections:
            box = {
                "cls_id": int(d["class_id"]),
                "label": d["label"],
                "score": float(d["score"]),
                "coordinate": [float(v) for v in d["bbox"]],
            }
            if d.get("quad"):
                box["quad"] = np.asarray(d["quad"], dtype=np.float64).reshape(-1, 2)
            elif d.get("polygon"):
                box["polygon_points"] = np.asarray(d["polygon"], dtype=np.float64).reshape(-1, 2)
            boxes.append(box)

        boxes = self._filter_overlap_boxes({"boxes": boxes}, self._layout_shape_mode)["boxes"] if boxes else []
        meta_by_box = {tuple(float(v) for v in b["coordinate"]): (b["cls_id"], b["score"]) for b in boxes}

        crop_kwargs = {}
        if correction is not None:
            crop_kwargs["page_homography"] = correction.homography
            crop_kwargs["rot90_k"] = correction.rot90_k

        cropped = self._crop_by_boxes(rgb, boxes, self._layout_shape_mode, **crop_kwargs) if boxes else []
        merged = (
            self._merge_blocks(
                cropped,
                non_merge_labels=NON_MERGE_LABELS,
                layout_shape_mode=self._layout_shape_mode,
                page_correction=correction,
            )
            if cropped
            else []
        )

        blocks: List[Dict] = []
        for block in merged:
            label = str(block["label"])
            class_id, score = meta_by_box.get(tuple(float(v) for v in block["box"]), (-1, 0.0))
            poly = polygon_to_list(block.get("polygon_points") or block.get("quad"))
            blk = {
                "label": label,
                "class_id": class_id,
                "score": score,
                "bbox": [int(round(float(v))) for v in block["box"]],
                "image": block.get("img"),
                "polygon": poly,
                "skip_vlm": label in self.skip_vlm_labels,
                "group_id": block.get("group_id"),
            }
            if block.get("crop_matrix") is not None:
                blk["crop_matrix"] = block["crop_matrix"]
            blocks.append(blk)
        return blocks

    def model_ref(self) -> str:
        return getattr(self, "_model_dir", "") or str(self.config.get("model_dir", "") or "")

    @staticmethod
    def validate_config(layout_cfg: Dict) -> None:
        model_dir = str(layout_cfg.get("model_dir", "") or "").strip()
        if not model_dir:
            raise ValueError("layout.model_dir is required for provider ppdoclayout4_paddlex (Paddle inference dir)")
        if not (Path(model_dir) / PARAMS_FILENAME).is_file():
            raise FileNotFoundError(
                "layout.model_dir is not a Paddle inference dir (missing %s): %s" % (PARAMS_FILENAME, model_dir)
            )
        check_model_is_v4(model_dir, layout_cfg.get("model_name", ""))
        shape_mode = str(layout_cfg.get("shape_mode", LAYOUT_SHAPE_MODE) or LAYOUT_SHAPE_MODE)
        if shape_mode not in LAYOUT_SHAPE_MODES:
            raise ValueError(
                "layout.shape_mode must be one of %s, got %r" % (", ".join(LAYOUT_SHAPE_MODES), shape_mode)
            )
        if "unclip_ratio" in layout_cfg:
            _validate_unclip_ratio(layout_cfg["unclip_ratio"])
        conf_thresh = layout_cfg.get("deform_conf_thresh", LAYOUT_DEFORM_CONF_THRESH)
        if isinstance(conf_thresh, bool) or not isinstance(conf_thresh, (int, float)) or not 0.0 <= float(conf_thresh) <= 1.0:
            raise ValueError("layout.deform_conf_thresh must be a number in [0, 1], got %r" % (conf_thresh,))
        for key, default in (
            ("deform_min_roll", LAYOUT_DEFORM_MIN_ROLL),
            ("deform_min_shear", LAYOUT_DEFORM_MIN_SHEAR),
            ("deform_min_keystone", LAYOUT_DEFORM_MIN_KEYSTONE),
        ):
            val = layout_cfg.get(key, default)
            if isinstance(val, bool) or not isinstance(val, (int, float)) or float(val) < 0:
                raise ValueError("layout.%s must be a non-negative number, got %r" % (key, val))
