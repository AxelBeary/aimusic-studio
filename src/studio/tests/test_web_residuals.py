"""Studio 前端纯逻辑回归：在 Node 的 vm 里用假 DOM 加载 app.js。

约定：每条用例对应一份复核意见的稳定编号（R1/R2/R3），断言读的是产品
函数（layout/stepPlayhead）而不是内部标志，避免「只写不读」类假绿。

不依赖浏览器 / Playwright；浏览器全链路仍由 tools/e2e_playwright.mjs 负责。
每条用例对应复核报告 rev-studio-ui 的一条观察项。
"""
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("app_harness.mjs")

pytestmark = pytest.mark.skipif(
    NODE is None, reason="需要 node 才能回归前端纯逻辑（浏览器 e2e 另跑）")


def run_case(case):
    proc = subprocess.run(
        [NODE, str(HARNESS), case], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120)
    assert proc.returncode == 0, (
        f"harness case {case} failed (exit {proc.returncode})\n"
        + proc.stdout + proc.stderr)
    return proc.stdout


def test_step_playhead_keeps_time_through_long_suspension():
    """长挂起（后台标签页/休眠）后，播放头不得丢掉超过 0.25s 的真实时间。"""
    assert "ok - stepPlayhead" in run_case("step-playhead")


def test_pps_capped_state_is_consumed_by_the_product_ui():
    """ppsCapped 不能只写不读：长曲被压缩放时，产品界面要显示真实 pps。"""
    assert "ok - ppsCapped" in run_case("pps-capped")


def test_ctrl_wheel_zoom_is_not_reverted_by_layout():
    """滚轮缩放也必须写 ppsWanted，否则 layout 把它拉回旧值（R4）。"""
    assert "ok - wheel-zoom:" in run_case("wheel-zoom")


def test_pps_capped_survives_repeated_layout_and_resize():
    """同曲第二次 layout 不得清掉已压缩状态（resize 会静默让提示消失）。"""
    assert "ok - pps-capped-twice:" in run_case("pps-capped-twice")
