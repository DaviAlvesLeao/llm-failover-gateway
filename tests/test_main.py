import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest

from fake_provider.__main__ import address as fake_address
from llm_gateway.__main__ import address


def start(**env):
    command = [sys.executable, "-m", "llm_gateway"]
    env = {"PATH": os.environ["PATH"]} | env
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=20)


def test_missing_configuration_stops_the_start():
    result = start(GATEWAY_CONFIG="nowhere.yaml")
    assert result.returncode == 2
    assert "nowhere.yaml" in result.stderr
    assert len(result.stderr.splitlines()) == 1


def test_only_this_machine_by_default():
    assert address({}) == ("127.0.0.1", 8200)
    assert fake_address({}) == ("127.0.0.1", 8201)


def test_address_can_be_changed():
    assert address({"GATEWAY_HOST": "0.0.0.0", "GATEWAY_PORT": "9000"}) == ("0.0.0.0", 9000)
    assert fake_address({"FAKE_HOST": "0.0.0.0", "FAKE_PORT": "9001"}) == ("0.0.0.0", 9001)


@pytest.mark.parametrize("port", ["abc", "0", "70000"])
def test_bad_port_stops_the_start(port):
    result = start(GATEWAY_PORT=port)
    assert result.returncode == 2
    assert "GATEWAY_PORT" in result.stderr
    assert len(result.stderr.splitlines()) == 1


def test_starts_and_stops_cleanly_with_ctrl_c(tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {"PATH": os.environ["PATH"], "GATEWAY_PORT": str(port), "GATEWAY_KEY_INVOICE_DESK": "x"}
    output = tmp_path / "output.txt"
    with output.open("w") as file:
        command = [sys.executable, "-m", "llm_gateway"]
        process = subprocess.Popen(command, env=env, stdout=file, stderr=file)
        try:
            wait_until_healthy(f"http://127.0.0.1:{port}/health")
            process.send_signal(signal.SIGINT)
            assert process.wait(timeout=10) == 0
        finally:
            process.kill()
    assert "Traceback" not in output.read_text()


def wait_until_healthy(url):
    for _ in range(100):
        try:
            if httpx.get(url, trust_env=False).status_code == 200:
                return
        except httpx.TransportError:
            time.sleep(0.1)
    raise AssertionError("the gateway did not start")
