"""docs/25 P2 回归：日志文件落盘（api / worker 分目录）。

守两条：
1. `LOG_TO_FILE` 开启时真的写文件，且每行是 JSON、带 trace_id（供排查）；
2. **目录不可写时服务不能挂**——日志只是辅助能力，绝不能因为它拖垮启动
   （容器里 `./logs` 权限没设对被 `install.sh` 预警过，真实会发生）。
"""
from __future__ import annotations

import importlib
import json
import logging
import sys

import pytest


def _reload_logging(monkeypatch, *, log_dir: str, to_file: bool = True, env: str = "prod"):
    """按指定配置重新加载 config+logging，返回 logging 模块。"""
    for mod in ("app.core.logging", "app.core.config"):
        sys.modules.pop(mod, None)
    monkeypatch.setenv("LOG_DIR", log_dir)
    monkeypatch.setenv("LOG_TO_FILE", "true" if to_file else "false")
    monkeypatch.setenv("APP_ENV", env)
    return importlib.import_module("app.core.logging")


@pytest.fixture()
def restore_logging():
    """用例结束后把 logging 恢复成默认状态，避免污染其它用例。"""
    yield
    for mod in ("app.core.logging", "app.core.config"):
        sys.modules.pop(mod, None)
    import importlib as _il

    lg = _il.import_module("app.core.logging")
    lg.setup_logging()


class TestFileLogging:
    def test_writes_json_with_trace_id(self, tmp_path, monkeypatch, restore_logging):
        lg = _reload_logging(monkeypatch, log_dir=str(tmp_path / "logs"))
        lg.setup_logging()
        logger = lg.get_logger("test.p2")

        token = lg.trace_id_var.set("aaaabbbbccccdddd")
        logger.info("hello-p2")
        logger.error("boom-p2", extra={"path": "/api/v1/x", "duration_ms": 42})
        lg.trace_id_var.reset(token)
        for h in logging.getLogger().handlers:
            h.flush()

        f = tmp_path / "logs" / "app.log"
        assert f.exists(), "LOG_TO_FILE=true 时必须落盘"

        rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(rows) >= 2
        assert all(r["trace_id"] == "aaaabbbbccccdddd" for r in rows), "每行都要带 trace_id"
        err = [r for r in rows if r["level"] == "ERROR"][-1]
        assert err["path"] == "/api/v1/x", "extra 字段（path/duration_ms）要进 JSON"
        assert err["duration_ms"] == 42

    def test_unwritable_dir_does_not_raise(self, monkeypatch, restore_logging):
        """目录不可用 → 只告警、不抛异常、服务照常启动（handler 退化为仅控制台）。"""
        # Windows 下非法盘符必然不可写；POSIX 用 /proc 下的只读路径
        bad_dir = r"Z:\definitely-not-a-drive\logs" if sys.platform == "win32" else "/proc/1/not-writable"
        lg = _reload_logging(monkeypatch, log_dir=bad_dir)
        lg.setup_logging()  # 不抛异常即为通过

        assert lg.current_log_file() is not None  # 配置生效
        assert len(logging.getLogger().handlers) >= 1, "至少要有控制台 handler"

    def test_disabled_by_default(self, tmp_path, monkeypatch, restore_logging):
        """LOG_TO_FILE=false（开发默认）时不建文件 handler。"""
        lg = _reload_logging(monkeypatch, log_dir=str(tmp_path / "logs"), to_file=False)
        lg.setup_logging()
        assert lg.current_log_file() is None
        assert not (tmp_path / "logs" / "app.log").exists()

    def test_trace_id_filter_falls_back_to_contextvar(self, tmp_path, monkeypatch, restore_logging):
        """record 上没有 trace_id 时，filter 用 ContextVar 兜底（保证每条都有）。"""
        lg = _reload_logging(monkeypatch, log_dir=str(tmp_path / "logs"))
        lg.setup_logging()
        token = lg.trace_id_var.set("1111222233334444")
        lg.get_logger("test.p2").warning("no-extra")
        lg.trace_id_var.reset(token)
        for h in logging.getLogger().handlers:
            h.flush()

        rows = [
            json.loads(x)
            for x in (tmp_path / "logs" / "app.log").read_text(encoding="utf-8").splitlines()
            if x.strip()
        ]
        assert any(r["trace_id"] == "1111222233334444" for r in rows), "ContextVar 兜底失效"
