from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy"))

import akash  # noqa: E402
import generate_sdl as gen  # noqa: E402


@pytest.fixture
def cfg():
    c = gen.load_config(gen.DEFAULT_CONFIG)
    c["api_image"] = "ghcr.io/o/r-api:abc1234"
    return c


def test_config_and_sdl_valid(cfg):
    gen.validate(cfg, strict=True)
    sdl = gen.build_sdl(cfg)
    gen.validate_sdl(sdl)
    assert sdl["version"] == "2.0"
    llm_to = sdl["services"]["llm"]["expose"][0]["to"]
    assert llm_to == [{"service": "api"}]  # llm is never public
    assert sdl["services"]["api"]["expose"][0]["to"] == [{"global": True}]
    assert sdl["profiles"]["compute"]["llm"]["resources"]["gpu"]["units"] == 1


def test_committed_sdl_matches_generator():
    c = gen.load_config(gen.DEFAULT_CONFIG)
    assert gen.DEFAULT_OUT.read_text() == gen.to_yaml(gen.build_sdl(c)), "re-run deploy/generate_sdl.py"


@pytest.mark.parametrize("image", ["vllm/vllm-openai:latest", "vllm/vllm-openai", "x/y:nightly"])
def test_rejects_unpinned_images(cfg, image):
    cfg["llm_image"] = image
    with pytest.raises(gen.ConfigError):
        gen.validate(cfg)


def test_rejects_placeholder_tag_in_strict():
    c = gen.load_config(gen.DEFAULT_CONFIG)
    c["api_image"] = "ghcr.io/o/r-api:REPLACE_WITH_GIT_SHA"
    gen.validate(dict(c))
    with pytest.raises(gen.ConfigError):
        gen.validate(dict(c), strict=True)


@pytest.mark.parametrize("field,value", [
    ("gpu_models", ["fakegpu"]), ("gpu_models", ["t4"]), ("max_price_llm", 0),
    ("max_price_llm", 10**7), ("denom", "usd"), ("memory", "lots"), ("gpu_units", 0),
])
def test_rejects_bad_values(cfg, field, value):
    cfg[field] = value
    with pytest.raises(gen.ConfigError):
        gen.validate(cfg)


def test_missing_key(cfg):
    del cfg["llm_model"]
    with pytest.raises(gen.ConfigError):
        gen.validate(cfg)


def test_repo_files_contain_only_placeholders():
    text = gen.DEFAULT_OUT.read_text()
    assert "API_TOKEN=REPLACE_AT_DEPLOY" in text and "SLACK_WEBHOOK_URL=REPLACE_AT_DEPLOY" in text


def test_render_with_secrets_in_memory(cfg):
    sdl = gen.build_sdl(cfg)
    out = gen.render_with_secrets(sdl, {"API_TOKEN": "tok-123", "SLACK_WEBHOOK_URL": None})
    env = yaml.safe_load(out)["services"]["api"]["env"]
    assert "API_TOKEN=tok-123" in env
    assert not any(e.startswith("SLACK_WEBHOOK_URL") for e in env)  # unset optional secret dropped
    assert "REPLACE_AT_DEPLOY" in yaml.safe_dump(sdl)  # original untouched


def test_registry_credentials_need_token(cfg):
    cfg["registry_credentials"] = True
    sdl = gen.build_sdl(cfg)
    with pytest.raises(gen.ConfigError):
        gen.render_with_secrets(sdl, {"API_TOKEN": "t"})
    out = gen.render_with_secrets(sdl, {"API_TOKEN": "t", "GHCR_PULL_TOKEN": "ghp_x"})
    assert yaml.safe_load(out)["services"]["api"]["credentials"]["host"] == "https://ghcr.io"


def test_redaction(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "supersecret-token")
    monkeypatch.setenv("AKASH_CONSOLE_API_KEY", "ak-key-999")
    assert "supersecret" not in akash.redact("x API_TOKEN=supersecret-token key ak-key-999")
    assert "ak-key-999" not in akash.redact("ak-key-999")


def test_close_is_dry_run_without_yes(monkeypatch, capsys):
    monkeypatch.setenv("AKASH_CONSOLE_API_KEY", "k")
    monkeypatch.setattr(akash, "request", lambda *a, **k: pytest.fail("must not call API"))
    assert akash.main(["close", "--dseq", "123"]) == 0
    assert "DRY RUN" in capsys.readouterr().out


def test_accept_is_dry_run_without_yes(monkeypatch, capsys):
    monkeypatch.setattr(akash, "request", lambda *a, **k: pytest.fail("must not call API"))
    assert akash.main(["accept", "--dseq", "1", "--provider", "akash1abc"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "akash1abc" in out


def test_create_dry_run_redacts(monkeypatch, capsys):
    monkeypatch.setenv("API_TOKEN", "very-secret-value")
    monkeypatch.setattr(akash, "request", lambda *a, **k: pytest.fail("must not call API"))
    rc = akash.main(["create", "--api-image", "ghcr.io/o/r-api:abc1234"])
    out = capsys.readouterr().out
    assert rc == 0 and "very-secret-value" not in out and "***REDACTED***" in out


def test_explain_insufficient_funds():
    msg = akash.explain(akash.ApiError(400, '{"message":"insufficient balance"}', "/v1/deployments"))
    assert "Insufficient funds" in msg


def test_torchcodec_workaround_command(cfg):
    cfg["llm_remove_torchcodec"] = True
    llm = gen.build_sdl(cfg)["services"]["llm"]
    assert llm["command"] == ["/bin/bash", "-c"]
    script = llm["args"][0]
    assert "uninstall -y torchcodec" in script
    assert "exec vllm serve Qwen/Qwen2.5-7B-Instruct" in script and "--port 8000" in script


def test_default_args_without_workaround(cfg):
    cfg.update(llm_remove_torchcodec=False, llm_predownload=False, llm_enforce_eager=False)
    llm = gen.build_sdl(cfg)["services"]["llm"]
    assert "command" not in llm and llm["args"][:2] == ["--model", "Qwen/Qwen2.5-7B-Instruct"]


def test_predownload_and_eager(cfg):
    cfg.update(llm_remove_torchcodec=True, llm_predownload=True, llm_enforce_eager=True)
    llm = gen.build_sdl(cfg)["services"]["llm"]
    script = llm["args"][0]
    assert script.index("uninstall -y torchcodec") < script.index("snapshot_download") < script.index("exec vllm serve")
    assert "--enforce-eager" in script and "HF_HUB_DISABLE_XET=1" in llm["env"]
