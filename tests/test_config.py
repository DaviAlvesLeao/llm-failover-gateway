import copy

import pytest
import yaml

from llm_gateway.config import ConfigError, load_settings

ENV = {"APP_KEY": "app-secret", "OTHER_KEY": "other-secret", "CLOUD_KEY": "cloud-secret"}
VALID = {
    "providers": {
        "local": {"base_url": "http://localhost:11434/v1/", "external": False},
        "cloud": {
            "base_url": "https://cloud.example/v1",
            "api_key_env": "CLOUD_KEY",
            "external": True,
        },
    },
    "routes": {"extraction": {"targets": [{"provider": "local", "model": "small"}]}},
    "apps": {"desk": {"api_key_env": "APP_KEY"}},
}


@pytest.fixture
def config():
    return copy.deepcopy(VALID)


@pytest.fixture
def load(tmp_path):
    def _load(config, env=ENV):
        path = tmp_path / "gateway.yaml"
        path.write_text(config if isinstance(config, str) else yaml.safe_dump(config))
        return load_settings(path, env)

    return _load


def test_loads_routes_and_keys(config, load):
    settings = load(config)
    route = settings.routes["extraction"]
    target = route.targets[0]
    assert route.name == "extraction"
    assert route.deadline_seconds == 110
    assert target.model == "small"
    assert target.timeout_seconds == 60
    assert target.provider.name == "local"
    assert target.provider.base_url == "http://localhost:11434/v1"
    assert target.provider.api_key is None
    assert settings.app_keys == {"desk": "app-secret"}


def test_external_provider_needs_permission(config, load):
    route = config["routes"]["extraction"]
    route["targets"][0]["provider"] = "cloud"
    with pytest.raises(ConfigError, match=r"routes\.extraction.*allow_external"):
        load(config)
    route["allow_external"] = True
    provider = load(config).routes["extraction"].targets[0].provider
    assert provider.external
    assert provider.api_key == "cloud-secret"


def test_external_must_be_declared(config, load):
    del config["providers"]["local"]["external"]
    with pytest.raises(ConfigError, match=r"providers\.local\.external"):
        load(config)


def test_rejects_more_than_one_target(config, load):
    config["routes"]["extraction"]["targets"] *= 2
    with pytest.raises(ConfigError, match=r"routes\.extraction.*only one target is supported"):
        load(config)


def test_rejects_unknown_option(config, load):
    config["routes"]["extraction"]["check_answer"] = True
    with pytest.raises(ConfigError, match=r"routes\.extraction\.check_answer"):
        load(config)


@pytest.mark.parametrize("value", [None, "", "  "])
@pytest.mark.parametrize("name", ["APP_KEY", "CLOUD_KEY"])
def test_rejects_missing_or_empty_key(config, load, name, value):
    env = {key: secret for key, secret in ENV.items() if key != name}
    if value is not None:
        env[name] = value
    with pytest.raises(ConfigError, match=rf"api_key_env.*{name}"):
        load(config, env)


def test_rejects_shared_app_key(config, load):
    config["apps"]["other"] = {"api_key_env": "OTHER_KEY"}
    with pytest.raises(ConfigError, match=r"apps\.other") as error:
        load(config, ENV | {"OTHER_KEY": "app-secret"})
    assert "app-secret" not in str(error.value)


def test_rejects_unknown_provider(config, load):
    config["routes"]["extraction"]["targets"][0]["provider"] = "nowhere"
    with pytest.raises(ConfigError, match=r"routes\.extraction\.targets\[0\]\.provider"):
        load(config)


@pytest.mark.parametrize("section", ["routes", "apps"])
def test_rejects_empty_routes_or_apps(config, load, section):
    config[section] = {}
    with pytest.raises(ConfigError, match=section):
        load(config)


def test_rejects_route_without_targets(config, load):
    config["routes"]["extraction"]["targets"] = []
    with pytest.raises(ConfigError, match=r"routes\.extraction\.targets"):
        load(config)


@pytest.mark.parametrize("text", ["providers: [", "", "- a list", "? [a, b]\n: c"])
def test_rejects_broken_yaml(load, text):
    with pytest.raises(ConfigError):
        load(text)


def test_rejects_missing_file(tmp_path):
    with pytest.raises(ConfigError, match=r"missing\.yaml"):
        load_settings(tmp_path / "missing.yaml", ENV)


@pytest.mark.parametrize("seconds", [0, -1, float("inf"), float("nan")])
def test_rejects_impossible_time_limits(config, load, seconds):
    config["routes"]["extraction"]["deadline_seconds"] = seconds
    with pytest.raises(ConfigError, match=r"routes\.extraction\.deadline_seconds"):
        load(config)


def test_rejects_address_that_is_not_http(config, load):
    config["providers"]["local"]["base_url"] = "localhost:11434"
    with pytest.raises(ConfigError, match=r"providers\.local\.base_url"):
        load(config)


def test_secrets_stay_out_of_repr(config, load):
    config["routes"]["extraction"] = {
        "allow_external": True,
        "targets": [{"provider": "cloud", "model": "big"}],
    }
    text = repr(load(config))
    assert "cloud-secret" not in text
    assert "app-secret" not in text


@pytest.mark.parametrize("value", ["chave-ç", "two\nlines"])
def test_rejects_key_that_cannot_be_a_header(config, load, value):
    with pytest.raises(ConfigError, match=r"apps\.desk") as error:
        load(config, ENV | {"APP_KEY": value})
    assert value not in str(error.value)


@pytest.mark.parametrize("section", ["apps", "providers"])
def test_key_typed_in_place_of_its_variable_is_not_shown(config, load, section):
    entry = next(iter(config[section].values()))
    entry["api_key_env"] = "sk-proj-REALSECRET"
    with pytest.raises(ConfigError, match=r"api_key_env") as error:
        load(config)
    assert "REALSECRET" not in str(error.value)


@pytest.mark.parametrize(
    "address",
    [
        "http://localhost:abc/v1",
        "http://localhost:99999/v1",
        "http://user:pass@localhost/v1",
        "http://localhost/v1?key=1",
    ],
)
def test_rejects_unusable_address(config, load, address):
    config["providers"]["local"]["base_url"] = address
    with pytest.raises(ConfigError, match=r"providers\.local\.base_url"):
        load(config)


def test_rejects_repeated_yaml_keys(config, load):
    text = yaml.safe_dump(config).replace("external: true", "external: true\n    external: false")
    with pytest.raises(ConfigError, match=r"'external' is repeated near line \d+"):
        load(text)


def test_rejects_impossible_yaml_date(config, load):
    text = yaml.safe_dump(config).replace("model: small", "model: 2026-13-45")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load(text)
