from pathlib import Path

from llm_gateway.config import load_settings

CONFIG = Path(__file__).parents[1] / "config"


def test_gateway_config_stays_on_this_machine():
    settings = load_settings(CONFIG / "gateway.yaml", {"GATEWAY_KEY_INVOICE_DESK": "x"})
    assert list(settings.routes) == ["invoice-extraction-pinned"]
    route = settings.routes["invoice-extraction-pinned"]
    [target] = route.targets
    assert target.model == "qwen2.5:7b"
    assert not target.provider.external
    # Invoice Desk gives up after 120 seconds. The gateway has to answer first.
    assert route.deadline_seconds < 120


def test_simulated_config_needs_no_real_model():
    settings = load_settings(CONFIG / "simulated.yaml", {"GATEWAY_KEY_DEMO": "x"})
    [target] = settings.routes["demo"].targets
    assert target.provider.base_url == "http://fake-primary:8201/v1"
