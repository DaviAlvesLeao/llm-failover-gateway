"""Reads the configuration file. Anything doubtful stops the gateway from starting."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

import httpx
import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from llm_gateway.domain.routes import Provider, Route, Target


class ConfigError(ValueError):
    """The configuration cannot be used. The message never contains a key."""


@dataclass(frozen=True)
class Settings:
    routes: Mapping[str, Route]
    app_keys: Mapping[str, str] = field(repr=False)


def _usable_address(value: str) -> str:
    try:
        url = httpx.URL(value)
        valid_port = url.port is None or 1 <= url.port <= 65535
    except httpx.InvalidURL:
        raise ValueError("is not a valid address") from None
    if not valid_port:
        raise ValueError("has an impossible port")
    if url.userinfo or url.query or url.fragment:
        raise ValueError("must not contain credentials, a query or a fragment")
    return value


Address = Annotated[str, Field(pattern=r"^https?://[^/\s]+"), AfterValidator(_usable_address)]
Seconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
# Names travel in response headers, which only take plain characters.
Name = Annotated[str, Field(pattern=r"^[ -~]+$")]

# Strict, so a key typed here by mistake is refused without being shown.
Variable = Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]*$")]


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Provider(_Section):
    base_url: Address
    api_key_env: Variable | None = None
    external: bool


class _Target(_Section):
    provider: Name
    model: Name
    timeout_seconds: Seconds = 60


class _Route(_Section):
    targets: Annotated[list[_Target], Field(min_length=1)]
    allow_external: bool = False
    deadline_seconds: Seconds = 110


class _App(_Section):
    api_key_env: Variable


class _File(_Section):
    providers: Annotated[dict[Name, _Provider], Field(min_length=1)]
    routes: Annotated[dict[Name, _Route], Field(min_length=1)]
    apps: Annotated[dict[Name, _App], Field(min_length=1)]


class _Loader(yaml.SafeLoader):
    """Refuses repeated keys. YAML would silently keep only the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen = set()
        for key in (key for key, _ in node.value if isinstance(key, yaml.ScalarNode)):
            if key.value in seen:
                line = key.start_mark.line + 1
                raise ConfigError(f"{key.value!r} is repeated near line {line}")
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def load_settings(path: Path, env: Mapping[str, str]) -> Settings:
    file = _read(path)
    providers = {
        name: Provider(
            name=name,
            base_url=raw.base_url.rstrip("/"),
            api_key=_secret(f"providers.{name}", raw.api_key_env, env) if raw.api_key_env else None,
            external=raw.external,
        )
        for name, raw in file.providers.items()
    }
    return Settings(
        routes={name: _route(name, raw, providers) for name, raw in file.routes.items()},
        app_keys=_app_keys(file.apps, env),
    )


def _read(path: Path) -> _File:
    try:
        content = yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {path}: {type(error).__name__}") from None
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise ConfigError(f"{path} is not valid YAML{where}") from None
    except ConfigError:
        raise
    except ValueError:
        raise ConfigError(f"{path} is not valid YAML: it has an impossible value") from None
    try:
        return _File.model_validate(content)
    except ValidationError as error:
        # Only the place and the rule are shown, in case someone typed a key into the file.
        problems = [f"{_path(e['loc']) or path}: {e['msg']}" for e in error.errors()]
        raise ConfigError("; ".join(problems)) from None


def _path(parts: tuple[str | int, ...]) -> str:
    text = "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in parts)
    return text.removeprefix(".")


def _secret(place: str, variable: str, env: Mapping[str, str]) -> str:
    value = env.get(variable, "").strip()
    if not value:
        raise ConfigError(f"{place}.api_key_env: the variable {variable} is missing or empty")
    if not (value.isascii() and value.isprintable()):
        raise ConfigError(f"{place}.api_key_env: {variable} has characters a key cannot have")
    return value


def _route(name: str, raw: _Route, providers: Mapping[str, Provider]) -> Route:
    if len(raw.targets) > 1:
        raise ConfigError(f"routes.{name}.targets: only one target is supported for now")
    targets = []
    for index, target in enumerate(raw.targets):
        place = f"routes.{name}.targets[{index}].provider"
        provider = providers.get(target.provider)
        if provider is None:
            raise ConfigError(f"{place}: there is no provider named {target.provider!r}")
        if provider.external and not raw.allow_external:
            raise ConfigError(
                f"{place}: {target.provider!r} is external, and the route does not set "
                "allow_external: true"
            )
        targets.append(Target(provider, target.model, target.timeout_seconds))
    return Route(name, tuple(targets), raw.deadline_seconds)


def _app_keys(apps: Mapping[str, _App], env: Mapping[str, str]) -> dict[str, str]:
    keys: dict[str, str] = {}
    for name, app in apps.items():
        key = _secret(f"apps.{name}", app.api_key_env, env)
        if key in keys.values():
            raise ConfigError(f"apps.{name}.api_key_env: another application uses the same key")
        keys[name] = key
    return keys
