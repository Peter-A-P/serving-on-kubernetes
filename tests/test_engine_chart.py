"""Triton and TensorRT-LLM start with vLLM's settings, and the workflow runs the levels the
table is defined over."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from ballast import engines

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy" / "helm" / "ballast"


def _render(*sets: str) -> subprocess.CompletedProcess[str]:
    helm = shutil.which("helm")
    if helm is None:
        pytest.fail("helm is needed to render the chart (CI installs it)")
    argv = [helm, "template", "t", str(CHART), "-f", str(CHART / "values-eks-coldstart.yaml")]
    for s in sets:
        argv += ["--set", s]
    return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8")


def _objects(*sets: str) -> dict[str, Any]:
    out = _render(*sets)
    assert out.returncode == 0, out.stderr
    return {f"{d['kind']}/{d['metadata']['name']}": d for d in yaml.safe_load_all(out.stdout) if d}


def _engine(name: str) -> tuple[dict[str, str], dict[str, Any]]:
    docs = _objects(f"server.engine={name}", "server.weights.source=hub")
    pod: dict[str, Any] = docs["Deployment/t-server"]["spec"]["template"]["spec"]
    data: dict[str, str] = docs["ConfigMap/t-server-engine"]["data"]
    return data, pod


def _vllm_flag(name: str) -> str:
    docs = _objects("server.engine=vllm", "server.weights.source=hub")
    pod = docs["Deployment/t-server"]["spec"]["template"]["spec"]
    args = pod["containers"][0]["args"]
    return str(args[args.index(name) + 1])


def test_triton_gives_its_vllm_the_settings_of_ours() -> None:
    data, pod = _engine("triton")
    model = json.loads(data["model.json"])
    assert model["max_model_len"] == int(_vllm_flag("--max-model-len"))
    assert model["max_num_seqs"] == int(_vllm_flag("--max-num-seqs"))
    # Triton itself holds 3.2 of the card's 22.03 GiB, and vLLM will not start on a share that
    # is not free.
    assert 0.75 <= model["gpu_memory_utilization"] <= (22.03 - 3.2) / 22.03
    assert model["dtype"] == _vllm_flag("--dtype")
    assert model["enable_prefix_caching"] is True
    probe = pod["containers"][0]["readinessProbe"]["httpGet"]["path"]
    assert probe == "/health/ready"


@pytest.mark.parametrize("engine", ["triton", "trtllm"])
def test_the_other_engines_write_the_space_vllm_writes(engine: str, tmp_path: Path) -> None:
    """The start script's own Python, run on a template."""
    data, _ = _engine(engine)
    assert "/tmp/chat_template.jinja" in data["start.sh"].split("\nPY\n")[1]
    script = re.search(r"<<'PY'\n(.*?)\nPY\n", data["start.sh"], re.S)
    assert script
    source, out = tmp_path / "in.jinja", tmp_path / "out.jinja"
    code = script[1].replace("/weights/chat_template.jinja", source.as_posix())
    code = code.replace("/tmp/chat_template.jinja", out.as_posix())
    head, tail = "{{- bos_token -}}\n", "\n{{ a }}\n"
    source.write_text(head + "{{- messages[0]['content'] | trim -}}" + tail, encoding="utf-8")
    exec(code, {})
    written = out.read_text(encoding="utf-8")
    assert written == head + "{{- messages[0]['content'] | trim + ' ' -}}" + tail
    source.write_text("{{ a }}\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="system message"):
        exec(code, {})


def test_trtllm_reads_the_same_limits_and_sends_no_telemetry() -> None:
    data, pod = _engine("trtllm")
    config = yaml.safe_load(data["config.yaml"])
    assert config["max_seq_len"] == int(_vllm_flag("--max-model-len"))
    assert config["max_batch_size"] == int(_vllm_flag("--max-num-seqs"))
    assert config["dtype"] == _vllm_flag("--dtype")
    assert config["kv_cache_config"]["enable_block_reuse"] is True
    assert config["attn_backend"] == "FLASHINFER"  # the default cannot serve this model on an L4
    assert "--no-telemetry" in data["start.sh"]
    assert pod["containers"][0]["readinessProbe"]["httpGet"]["path"] == "/health"


def test_an_engine_without_its_weights_is_refused() -> None:
    out = _render("server.engine=triton")
    assert out.returncode != 0 and "server.weights.source=hub" in out.stderr


def test_the_workflow_runs_the_tables_levels_in_order() -> None:
    flow = yaml.safe_load((ROOT / ".github/workflows/engines.yml").read_text(encoding="utf-8"))
    inputs = flow[True]["workflow_dispatch"]["inputs"]  # YAML reads the key `on` as true
    assert [int(c) for c in inputs["levels"]["default"].split()] == [c for c, _ in engines.LEVELS]
    assert json.loads(inputs["engines"]["default"]) == list(engines.ENGINES)


def test_the_scorer_jobs_are_filled_by_what_the_workflow_exports() -> None:
    text = (ROOT / "deploy/eks/scorers.yaml").read_text(encoding="utf-8")
    flow = (ROOT / ".github/workflows/engines.yml").read_text(encoding="utf-8")
    named = re.search(r"envsubst '([^']*)'", flow)
    assert named
    assert set(re.findall(r"\$\{\w+\}", text)) == set(named[1].split())
    jobs = list(yaml.safe_load_all(text))
    assert [j["spec"]["backoffLimit"] for j in jobs] == [0, 0]
