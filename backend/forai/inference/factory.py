from __future__ import annotations

from forai.config import AppConfig, inference_trust
from forai.inference.base import ChatOptions, InferenceProvider, Timeouts
from forai.inference.ollama import OllamaProvider
from forai.inference.openai_compat import OpenAICompatibleProvider
from forai.inference.policy import Endpoint, check_endpoint
from forai.settings import InferenceSettings

_PROVIDERS: dict[str, type[InferenceProvider]] = {
    "ollama": OllamaProvider,
    "openai_compatible": OpenAICompatibleProvider,
}


def build_provider(settings: InferenceSettings, config: AppConfig) -> tuple[InferenceProvider, Endpoint]:
    """Create the configured provider after checking its endpoint against the policy."""
    endpoint = check_endpoint(settings.base_url, allow_lan=config.allow_lan_inference,
                              allow_public=config.allow_public_inference)
    trust = inference_trust(config)
    provider = _PROVIDERS[settings.provider](
        endpoint.url, Timeouts(connect=settings.connect_timeout_s, read=settings.request_timeout_s),
        api_key=settings.api_key, verify=trust.context if trust else True)
    return provider, endpoint


def refuses_oversized_input(provider_kind: str) -> bool:
    """Whether endpoints of this type can be asked to refuse input that does not fit."""
    provider = _PROVIDERS.get(provider_kind)
    return bool(provider and provider.refuses_oversized_input)


def chat_options(settings: InferenceSettings) -> ChatOptions:
    return ChatOptions(temperature=settings.temperature, num_ctx=settings.num_ctx,
                       max_output_tokens=settings.max_output_tokens, seed=settings.seed,
                       think=settings.think, keep_alive=settings.keep_alive)
