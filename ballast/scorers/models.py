"""09's and 17's scorers, and the one conversion Triton needs.

Both projects ship an XGBoost classifier exported to ONNX as a single `TreeEnsembleClassifier`
node, and ONNX Runtime scores that file as it is. Triton's FIL backend, the one that puts trees
on a GPU, does not read ONNX, so `xgboost_json` writes the same trees in XGBoost's own JSON:
the same splits, leaves and base score, nothing refitted. The benchmark refuses to time a
Triton model whose scores differ from ONNX Runtime's (`bench.check_parity`).

`inputs` makes the rows. A tree's work depends on which way each split sends the row, so rows
of noise would mostly fall down one side. Each value is therefore one of the model's own split
thresholds for that feature, or the largest float below it, drawn by seed: every split can go
either way, and anyone can regenerate the rows without either project's data. They are not
transactions, and no accuracy is claimed from them.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import numpy.typing as npt

Rows = npt.NDArray[np.float32]


class ScorerChanged(ValueError):
    """A scorer's bytes are not the pinned ones."""


@dataclass(frozen=True)
class Scorer:
    name: str
    #: What the row is called in the README.
    label: str
    features: int
    sha256: str
    #: Committed here, or fetched from the pinned commit of the project that owns it.
    path: str | None = None
    url: str | None = None


SCORERS: dict[str, Scorer] = {
    s.name: s
    for s in (
        Scorer(
            name="card-risk",
            label="09's card risk scorer",
            features=17,
            sha256="8d960d98574921f6c69f923e9f6b587859a91bd23a29237caec29791eeb01fc4",
            url="https://raw.githubusercontent.com/Peter-A-P/realtime-risk-platform/"
            "a4946bad137da435d5790ad8181a35724d6508e6/verdict/models/artifacts/champion.onnx",
        ),
        Scorer(
            name="transfer-fraud",
            label="17's transfer scorer",
            features=49,
            sha256="282891920e8a9c429c63a8c39d936aebdb4dea8cbb1cdd7d44ee137904067524",
            path="scorers/transfer-fraud.onnx",
        ),
    )
}


def load(scorer: Scorer, cache: Path, client: httpx.Client | None = None) -> bytes:
    """The scorer's ONNX bytes, checked against the pinned hash."""
    source = Path(scorer.path) if scorer.path else cache / f"{scorer.name}.onnx"
    if not source.is_file():
        if scorer.url is None:
            raise FileNotFoundError(source)
        http = client or httpx.Client(timeout=60, follow_redirects=True)
        response = http.get(scorer.url)
        response.raise_for_status()
        verify(scorer, response.content)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(response.content)
    return verify(scorer, source.read_bytes())


def verify(scorer: Scorer, data: bytes) -> bytes:
    got = hashlib.sha256(data).hexdigest()
    if got != scorer.sha256:
        raise ScorerChanged(f"{scorer.name}: sha256 {got}, pinned {scorer.sha256}")
    return data


@dataclass(frozen=True)
class Tree:
    """One tree, its arrays indexed by node; a leaf has no children and `value` is its weight."""

    left: list[int]
    right: list[int]
    feature: list[int]
    value: list[float]


@dataclass(frozen=True)
class Ensemble:
    features: int
    #: The base score, in log odds.
    base_logit: float
    trees: list[Tree]


def parse(data: bytes) -> Ensemble:
    """The trees in an ONNX file of the shape both projects export; anything else is refused."""
    import onnx

    model = onnx.load_model_from_string(data)
    if [n.op_type for n in model.graph.node] != ["TreeEnsembleClassifier"]:
        raise ValueError("expected exactly one TreeEnsembleClassifier node")
    a: dict[str, Any] = {
        x.name: onnx.helper.get_attribute_value(x) for x in model.graph.node[0].attribute
    }
    if a["post_transform"] != b"LOGISTIC" or len(a["base_values"]) != 1:
        raise ValueError("expected one logistic output")
    modes = set(a["nodes_modes"])
    if not modes <= {b"BRANCH_LT", b"LEAF"}:
        raise ValueError(f"expected x < threshold splits, got {modes}")
    if any(a["nodes_missing_value_tracks_true"]):
        raise ValueError("a missing value that goes left is not carried over")

    weights = {
        (t, n): w
        for t, n, w in zip(a["class_treeids"], a["class_nodeids"], a["class_weights"], strict=True)
    }
    nodes: dict[int, list[tuple[int, int, int, int, float]]] = defaultdict(list)
    for t, n, mode, lo, hi, f, v in zip(
        a["nodes_treeids"],
        a["nodes_nodeids"],
        a["nodes_modes"],
        a["nodes_truenodeids"],
        a["nodes_falsenodeids"],
        a["nodes_featureids"],
        a["nodes_values"],
        strict=True,
    ):
        if mode == b"LEAF":
            nodes[t].append((n, -1, -1, 0, weights[(t, n)]))
        else:
            nodes[t].append((n, lo, hi, f, v))
    trees = []
    for t in sorted(nodes):
        rows = sorted(nodes[t])
        if [r[0] for r in rows] != list(range(len(rows))):
            raise ValueError(f"tree {t} has gaps in its node numbers")
        trees.append(
            Tree(
                left=[r[1] for r in rows],
                right=[r[2] for r in rows],
                feature=[r[3] for r in rows],
                value=[r[4] for r in rows],
            )
        )
    features = model.graph.input[0].type.tensor_type.shape.dim[1].dim_value
    return Ensemble(features=features, base_logit=float(a["base_values"][0]), trees=trees)


def xgboost_json(e: Ensemble) -> str:
    """The ensemble as XGBoost's JSON model (the 2.x layout, which FIL's Treelite reads)."""
    trees = []
    for i, t in enumerate(e.trees):
        n = len(t.left)
        parents = [2147483647] * n
        for node in range(n):
            if t.left[node] >= 0:
                parents[t.left[node]] = parents[t.right[node]] = node
        trees.append(
            {
                "base_weights": [0.0] * n,
                "categories": [],
                "categories_nodes": [],
                "categories_segments": [],
                "categories_sizes": [],
                "default_left": [0] * n,
                "id": i,
                "left_children": t.left,
                "loss_changes": [0.0] * n,
                "parents": parents,
                "right_children": t.right,
                "split_conditions": t.value,
                "split_indices": t.feature,
                "split_type": [0] * n,
                "sum_hessian": [1.0] * n,
                "tree_param": {
                    "num_deleted": "0",
                    "num_feature": str(e.features),
                    "num_nodes": str(n),
                    "size_leaf_vector": "1",
                },
            }
        )
    base = 1 / (1 + math.exp(-e.base_logit))
    model = {
        "learner": {
            "attributes": {},
            "feature_names": [],
            "feature_types": [],
            "gradient_booster": {
                "model": {
                    "gbtree_model_param": {"num_parallel_tree": "1", "num_trees": str(len(trees))},
                    "iteration_indptr": list(range(len(trees) + 1)),
                    "tree_info": [0] * len(trees),
                    "trees": trees,
                },
                "name": "gbtree",
            },
            "learner_model_param": {
                "base_score": repr(base),
                "boost_from_average": "1",
                "num_class": "0",
                "num_feature": str(e.features),
                "num_target": "1",
            },
            "objective": {
                "name": "binary:logistic",
                "reg_loss_param": {"scale_pos_weight": "1"},
            },
        },
        "version": [2, 1, 4],
    }
    return json.dumps(model, separators=(",", ":"))


def inputs(e: Ensemble, rows: int, *, seed: int = 20261229) -> Rows:
    """Rows that can go either way at every split (see the module's docstring)."""
    rng = np.random.default_rng(seed)
    thresholds: dict[int, set[float]] = defaultdict(set)
    for t in e.trees:
        for left, f, v in zip(t.left, t.feature, t.value, strict=True):
            if left >= 0:
                thresholds[f].add(v)
    out = np.zeros((rows, e.features), dtype=np.float32)
    for f, values in thresholds.items():
        at = rng.choice(np.array(sorted(values), dtype=np.float32), rows)
        below = np.nextafter(at, np.float32(-np.inf))
        out[:, f] = np.where(rng.random(rows) < 0.5, at, below)
    return out


#: One file per device: the same trees, pinned to the CPU or to the GPU.
DEVICES = {"cpu": "KIND_CPU", "gpu": "KIND_GPU"}


def triton_name(scorer: str, device: str) -> str:
    return f"{scorer}-{device}"


def config_pbtxt(name: str, features: int, device: str, max_batch: int) -> str:
    """FIL's model configuration. `is_classifier` false returns the probability itself, not a
    class cut at 0.5."""
    return f"""name: "{name}"
backend: "fil"
max_batch_size: {max_batch}
input [{{ name: "input__0" data_type: TYPE_FP32 dims: [ {features} ] }}]
output [{{ name: "output__0" data_type: TYPE_FP32 dims: [ 1 ] }}]
instance_group [{{ count: 1 kind: {DEVICES[device]} }}]
parameters [
  {{ key: "model_type" value: {{ string_value: "xgboost_json" }} }},
  {{ key: "is_classifier" value: {{ string_value: "false" }} }}
]
"""


def write_repository(out: Path, cache: Path, devices: tuple[str, ...], max_batch: int) -> list[str]:
    """Triton's model repository: each scorer on each device."""
    names = []
    for s in SCORERS.values():
        e = parse(load(s, cache))
        if e.features != s.features:
            raise ValueError(f"{s.name} takes {e.features} features, expected {s.features}")
        body = xgboost_json(e)
        for device in devices:
            name = triton_name(s.name, device)
            version = out / name / "1"
            version.mkdir(parents=True, exist_ok=True)
            (version / "xgboost.json").write_text(body, encoding="utf-8")
            (out / name / "config.pbtxt").write_text(
                config_pbtxt(name, s.features, device, max_batch), encoding="utf-8"
            )
            names.append(name)
    return names
