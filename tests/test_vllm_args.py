"""The chart starts vLLM with 06's command line: the flags every one of 06's numbers was measured
with come from 06's tested code (smallprint.serve.launch.vllm_argv), not from a copy of them that
can drift. The chart may add only what 18 needs on top: the pinned revision, the host and
max-num-seqs."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from smallprint.quant.quality import Format
from smallprint.serve.launch import vllm_argv

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "ballast"
ADDED = ["--revision", "--host", "--max-num-seqs"]


def _render(*sets: str) -> dict[str, Any]:
    helm = shutil.which("helm")
    if helm is None:
        pytest.fail("helm is needed to render the chart (CI installs it)")
    argv = [helm, "template", "t", str(CHART), "--show-only", "templates/deployment.yaml"]
    for s in ("server.engine=vllm", *sets):
        argv += ["--set", s]
    out = subprocess.run(argv, check=True, capture_output=True, text=True).stdout
    doc: dict[str, Any] = yaml.safe_load(out)
    return doc


def _container(doc: dict[str, Any]) -> dict[str, Any]:
    container: dict[str, Any] = doc["spec"]["template"]["spec"]["containers"][0]
    return container


def _split(args: list[str]) -> tuple[list[str], list[str]]:
    """06's part, and the flags (with their values) 18 adds."""
    ours: list[str] = []
    theirs: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in ADDED:
            ours += args[i : i + 2]
            i += 2
        else:
            theirs.append(args[i])
            i += 1
    return theirs, ours


@pytest.mark.parametrize(
    ("sets", "model", "name", "fmt"),
    [
        ((), "Peter-A-P/smallprint-2b", "smallprint-2b", Format.BF16),
        (
            (
                "server.vllm.model=Peter-A-P/smallprint-7b-gptq",
                "server.servedModel=smallprint-7b",
                "server.vllm.format=gptq",
            ),
            "Peter-A-P/smallprint-7b-gptq",
            "smallprint-7b",
            Format.GPTQ,
        ),
    ],
)
def test_vllm_starts_with_06s_command_line(
    sets: tuple[str, ...], model: str, name: str, fmt: Format
) -> None:
    container = _container(_render(*sets))
    assert container["command"] == ["vllm", "serve"]
    theirs, ours = _split([str(a) for a in container["args"]])
    assert theirs == vllm_argv(model, name, fmt)[2:]
    assert ours[0::2] == ADDED


def test_the_weights_are_pinned_and_shm_is_mounted() -> None:
    doc = _render()
    args = [str(a) for a in _container(doc)["args"]]
    assert len(args[args.index("--revision") + 1]) == 40
    assert {"name": "shm", "mountPath": "/dev/shm"} in _container(doc)["volumeMounts"]
    assert doc["spec"]["template"]["spec"]["volumes"][0]["emptyDir"]["medium"] == "Memory"


def test_an_unknown_format_is_refused() -> None:
    with pytest.raises(subprocess.CalledProcessError):
        _render("server.vllm.format=awq")
