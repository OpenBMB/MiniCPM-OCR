"PP-DocLayoutV4 default provider, official PaddleOCR-VL-1.8 inference parameters, and deformation/quad cropping."
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

import minicpmvocr
from minicpmvocr.config import DEFAULT_CONFIG, load_config
from minicpmvocr.constants import (
    LAYOUT_DEFORM_CONF_THRESH,
    LAYOUT_DEFORM_MIN_KEYSTONE,
    LAYOUT_DEFORM_MIN_ROLL,
    LAYOUT_DEFORM_MIN_SHEAR,
    LAYOUT_SHAPE_MODE,
    LAYOUT_UNCLIP_RATIO,
    MERGE_BBOXES_MODE,
    MODEL_NAME,
    V3_MODEL_NAME,
)
from minicpmvocr.layouts import normalize_layout_provider, resolve_layout_provider_class
from minicpmvocr.layouts.ppdoclayout4_paddlex import PPDocLayoutV4PaddleXDetector
from minicpmvocr.pipeline._table_figures import tokenize_table_figures


def _make_v4_dir(tmp_path: Path, model_name: str = "PP-DocLayoutV4") -> Path:
    model_dir = tmp_path / f"{model_name}_infer"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "inference.pdiparams").write_bytes(b"weights")
    (model_dir / "inference.json").write_text("{}", encoding="utf-8")
    (model_dir / "inference.yml").write_text(f"Global:\n  model_name: {model_name}\n", encoding="utf-8")
    return model_dir


def test_default_config_uses_ppdoclayout_v4_with_official_parameters(tmp_path):
    assert MODEL_NAME == "PP-DocLayoutV4"
    assert V3_MODEL_NAME == "PP-DocLayoutV3"
    assert len(MERGE_BBOXES_MODE) == 25
    assert {k for k, v in MERGE_BBOXES_MODE.items() if v == "large"} == {3, 5, 6, 15, 17}
    assert all(v in ("large", "union") for v in MERGE_BBOXES_MODE.values())

    layout_defaults = DEFAULT_CONFIG["layout"]
    assert layout_defaults["provider"] == "ppdoclayout4_paddlex"
    assert layout_defaults["threshold"] == 0.3
    assert layout_defaults["nms"] is True
    assert layout_defaults["unclip_ratio"] == [1.0, 1.0]
    assert layout_defaults["shape_mode"] == "auto"
    assert layout_defaults["use_layout_deform"] is False
    assert layout_defaults["deform_conf_thresh"] == 0.9
    assert layout_defaults["deform_min_roll"] == 2.0
    assert layout_defaults["deform_min_shear"] == 2.0
    assert layout_defaults["deform_min_keystone"] == 2.0
    assert layout_defaults["split_formula"] is False

    model_dir = _make_v4_dir(tmp_path)
    cfg = load_config(
        str(Path(minicpmvocr.__file__).parent / "configs/minicpmvocr.yaml"),
        {"input": {"image_dir": str(tmp_path)}, "layout": {"model_dir": str(model_dir)}},
    )
    assert cfg["layout"]["provider"] == "ppdoclayout4_paddlex"
    assert cfg["layout"]["threshold"] == 0.3
    assert cfg["layout"]["nms"] is True
    assert cfg["layout"]["unclip_ratio"] == LAYOUT_UNCLIP_RATIO
    assert cfg["layout"]["shape_mode"] == LAYOUT_SHAPE_MODE
    assert cfg["layout"]["use_layout_deform"] is False
    assert cfg["layout"]["deform_conf_thresh"] == LAYOUT_DEFORM_CONF_THRESH
    assert cfg["layout"]["deform_min_roll"] == LAYOUT_DEFORM_MIN_ROLL
    assert cfg["layout"]["deform_min_shear"] == LAYOUT_DEFORM_MIN_SHEAR
    assert cfg["layout"]["deform_min_keystone"] == LAYOUT_DEFORM_MIN_KEYSTONE
    assert cfg["layout"]["split_formula"] is False


@pytest.mark.parametrize(
    "alias, expected",
    [
        ("paddlex", "ppdoclayout4_paddlex"),
        ("paddle", "ppdoclayout4_paddlex"),
        ("ppdoclayout4", "ppdoclayout4_paddlex"),
        ("ppdoclayoutv4", "ppdoclayout4_paddlex"),
        ("pp-doclayoutv4", "ppdoclayout4_paddlex"),
        ("ppdoclayoutv4_paddlex", "ppdoclayout4_paddlex"),
        ("pplayout-v4", "ppdoclayout4_paddlex"),
        ("pplayout_v4", "ppdoclayout4_paddlex"),
        ("pplayoutv4", "ppdoclayout4_paddlex"),
        ("ppdoclayout3", "ppdoclayout3_paddlex"),
        ("ppdoclayoutv3", "ppdoclayout3_paddlex"),
        ("pp-doclayoutv3", "ppdoclayout3_paddlex"),
    ],
)
def test_layout_aliases_route_v4_and_v3(alias, expected):
    assert normalize_layout_provider(alias) == expected
    cls = resolve_layout_provider_class({"provider": alias})
    assert cls.name == expected


def test_v4_validate_config_rejects_v3_weights_and_bad_params(tmp_path):
    v3_dir = _make_v4_dir(tmp_path, model_name="PP-DocLayoutV3")
    with pytest.raises(ValueError, match="only supports PP-DocLayoutV4"):
        PPDocLayoutV4PaddleXDetector.validate_config({"model_dir": str(v3_dir)})

    v4_dir = _make_v4_dir(tmp_path, model_name="PP-DocLayoutV4")
    PPDocLayoutV4PaddleXDetector.validate_config({"model_dir": str(v4_dir)})

    with pytest.raises(ValueError, match="layout.shape_mode"):
        PPDocLayoutV4PaddleXDetector.validate_config({"model_dir": str(v4_dir), "shape_mode": "triangle"})

    with pytest.raises(ValueError, match="layout.unclip_ratio"):
        PPDocLayoutV4PaddleXDetector.validate_config({"model_dir": str(v4_dir), "unclip_ratio": [1.0]})

    with pytest.raises(ValueError, match="layout.deform_conf_thresh"):
        PPDocLayoutV4PaddleXDetector.validate_config({"model_dir": str(v4_dir), "deform_conf_thresh": 1.5})

    with pytest.raises(ValueError, match="layout.deform_min_roll"):
        PPDocLayoutV4PaddleXDetector.validate_config({"model_dir": str(v4_dir), "deform_min_roll": -1.0})


def test_v4_detect_passes_bgr_and_preserves_quad_and_warp_params():
    seen = []

    class FakeModel:
        def predict(self, array, **kwargs):
            seen.append((array, kwargs))
            return [
                {
                    "boxes": [
                        {
                            "cls_id": 22,
                            "label": "text",
                            "score": 0.92,
                            "coordinate": [10.0, 20.0, 110.0, 80.0],
                            "quad": [[10, 20], [110, 21], [109, 80], [11, 79]],
                        }
                    ],
                    "warp_params": [1.5, 0.98, 0.2, 0.0, 0.0],
                }
            ]

    detector = PPDocLayoutV4PaddleXDetector({"model_dir": "", "device": "cpu"})
    detector._model = FakeModel()
    dets = detector.detect([Image.new("RGB", (120, 100), (255, 0, 0))])[0]

    arr, kwargs = seen[0]
    assert arr.shape == (100, 120, 3)
    assert arr[0, 0].tolist() == [0, 0, 255]  # BGR
    assert arr.flags["C_CONTIGUOUS"]
    assert kwargs == {"batch_size": 1, "layout_shape_mode": "auto", "filter_overlap_boxes": False}

    assert len(dets) == 1
    assert dets[0]["label"] == "text"
    assert dets[0]["quad"] == [[10.0, 20.0], [110.0, 21.0], [109.0, 80.0], [11.0, 79.0]]
    assert dets[0]["polygon"] == dets[0]["quad"]
    assert dets[0]["_warp_params"] == [1.5, 0.98, 0.2, 0.0, 0.0]


@pytest.mark.parametrize("use_deform", [False, True])
def test_v4_crop_honors_use_layout_deform_flag(use_deform):
    calls = {"plan": [], "crop": [], "merge": []}
    homography = np.eye(3, dtype=np.float64)
    fake_correction = SimpleNamespace(homography=homography, rot90_k=0)

    detector = PPDocLayoutV4PaddleXDetector({
        "model_dir": "",
        "device": "cpu",
        "use_layout_deform": use_deform,
    })

    def fake_plan(shape, warp_params, **kwargs):
        calls["plan"].append((shape, warp_params, kwargs))
        return fake_correction

    def fake_filter(payload, shape_mode):
        return payload

    def fake_crop(rgb, boxes, shape_mode, **kwargs):
        calls["crop"].append((shape_mode, kwargs))
        return [
            {
                "label": boxes[0]["label"],
                "box": boxes[0]["coordinate"],
                "img": rgb[20:80, 10:110].copy(),
                "quad": boxes[0]["quad"],
                **({"crop_matrix": homography} if "page_homography" in kwargs else {}),
            }
        ]

    def fake_merge(cropped, non_merge_labels, layout_shape_mode, page_correction=None):
        calls["merge"].append((layout_shape_mode, page_correction))
        return cropped

    detector._plan_page_correction = fake_plan
    detector._filter_overlap_boxes = fake_filter
    detector._crop_by_boxes = fake_crop
    detector._merge_blocks = fake_merge

    detections = [
        {
            "index": 0,
            "label": "table",
            "class_id": 21,
            "score": 0.95,
            "bbox": [10.0, 20.0, 110.0, 80.0],
            "quad": [[10.0, 20.0], [110.0, 20.0], [110.0, 80.0], [10.0, 80.0]],
            "polygon": [[10.0, 20.0], [110.0, 20.0], [110.0, 80.0], [10.0, 80.0]],
            "_warp_params": [5.0, 0.99, 0.0, 0.0, 0.0],
        }
    ]
    blocks = detector.crop(Image.new("RGB", (120, 100), (200, 200, 200)), detections)
    assert len(blocks) == 1
    if use_deform:
        assert len(calls["plan"]) == 1
        assert calls["plan"][0][2] == {
            "conf_thresh": 0.9,
            "min_roll": 2.0,
            "min_shear": 2.0,
            "min_keystone": 2.0,
        }
        assert calls["crop"][0][1] == {"page_homography": homography, "rot90_k": 0}
        assert calls["merge"][0][1] is fake_correction
        assert "crop_matrix" in blocks[0]
    else:
        assert calls["plan"] == []
        assert calls["crop"][0][1] == {}
        assert calls["merge"][0][1] is None
        assert "crop_matrix" not in blocks[0]


def test_tokenize_table_figures_maps_coordinates_through_crop_matrix():
    table_img = np.full((100, 100, 3), 128, dtype=np.uint8)
    # 90-degree counterclockwise rotation matrix mapping page [100..200, 100..200] -> crop [0..100, 0..100]
    # x' = y - 100, y' = 100 - (x - 100) = 200 - x
    crop_matrix = np.array(
        [
            [0.0, 1.0, -100.0],
            [-1.0, 0.0, 200.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    figures = [{"label": "image", "coordinate": (110, 120, 150, 160), "raw_bbox": [110, 120, 150, 160]}]
    painted, token_map, contained = tokenize_table_figures(
        table_img, [100.0, 100.0, 200.0, 200.0], figures, crop_matrix=crop_matrix
    )
    assert contained == [0]
    assert len(token_map) == 1
    # Mapped box: x' in [20, 60], y' in [50, 90]
    mapped_region = painted[50:90, 20:60]
    assert mapped_region.min() == 0 and mapped_region.max() == 255
    # Original unrotated position [20:60, 10:50] top corner [20:45, 10:19] should remain untouched (128)
    assert (painted[20:45, 10:19] == 128).all()


def test_layout_record_and_page_response_preserve_quad_polygons(tmp_path):
    from minicpmvocr.pipeline._layout_record import _build_layout_from_blocks
    from minicpmvocr.pipeline._response import page_response

    blocks = [
        {
            "label": "text",
            "class_id": 22,
            "score": 0.95,
            "bbox": [10, 20, 110, 80],
            "image": np.full((60, 100, 3), 255, dtype=np.uint8),
            "polygon": [[-2.0, 20.0], [112.0, 22.0], [108.0, 80.0], [10.0, 78.0]],
            "skip_vlm": False,
            "group_id": 0,
        },
        {
            "label": "text",
            "class_id": 22,
            "score": 0.91,
            "bbox": [120, 20, 200, 80],
            "image": None,
            "polygon": [[120.0, 21.0], [202.0, 20.0], [200.0, 81.0], [122.0, 79.0]],
            "skip_vlm": False,
            "group_id": 0,
        },
    ]
    layout, _ = _build_layout_from_blocks(
        image=Image.new("RGB", (200, 100)),
        image_id="p1",
        source_path="p1.png",
        source_type="image",
        page_index=0,
        detections=[],
        blocks=blocks,
        crops_root=tmp_path,
        crop_sink={},
    )
    assert len(layout["blocks"]) == 1
    b0 = layout["blocks"][0]
    assert b0["polygon"] == [[0, 20], [112, 22], [108, 80], [10, 78]]
    assert b0["region_polygons"] == [
        [[0, 20], [112, 22], [108, 80], [10, 78]],
        [[120, 21], [200, 20], [200, 81], [122, 79]],
    ]
    resp = page_response(
        layout=layout,
        blocks=[{"order": 0, "label": "text", "bbox": b0["bbox"], "content": "hi", "status": "ok"}],
        markdown="hi",
    )
    assert resp["ocr"]["blocks"][0]["polygon"] == b0["polygon"]
    assert resp["ocr"]["blocks"][0]["region_polygons"] == b0["region_polygons"]
