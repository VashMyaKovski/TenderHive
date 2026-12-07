import asyncio
import json
import logging
from typing import Literal

import httpx
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from modelgw.application import ModelCall
from modelgw.errors import Failure, GatewayError
from modelgw.schemas import (
    EmbeddingVector,
    OfferSummary,
    QuestionAnswerSuggestion,
    StructuredAnswer,
)


class _Message(BaseModel):
    content: str


class _Choice(BaseModel):
    finish_reason: str
    message: _Message


class _Completion(BaseModel):
    model: str
    choices: list[_Choice]


class _Embedding(BaseModel):
    index: int
    embedding: EmbeddingVector


class _Embeddings(BaseModel):
    model: str
    data: list[_Embedding]


_JSON = TypeAdapter(JsonValue)
_LOG = logging.getLogger("uvicorn.error.modelgw")


class OpenAICompatibleProvider:
    def __init__(
        self,
        client: httpx.AsyncClient,
        timeout: float,
        max_retries: int,
        retry_delay: float,
        max_completion_tokens: int,
        embedding_input_type: Literal["query", "passage"] | None,
        request_json_output: bool,
        reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None,
    ) -> None:
        self._client = client
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._max_completion_tokens = max_completion_tokens
        self._embedding_input_type = embedding_input_type
        self._request_json_output = request_json_output
        self._reasoning_effort = reasoning_effort

    async def infer(self, call: ModelCall) -> tuple[str, JsonValue]:
        if call.task == "embeddings":
            payload: dict[str, JsonValue] = {
                "model": call.model,
                "input": list(call.texts),
                "encoding_format": "float",
            }
            if self._embedding_input_type is not None:
                payload["input_type"] = self._embedding_input_type
            return self._embeddings(await self._post("embeddings", payload))

        sources: list[JsonValue] = [
            {"source_id": index, "text": text} for index, text in enumerate(call.texts, 1)
        ]
        evidence = _JSON.dump_json({"evidence": sources}).decode("utf-8")
        user_parts: list[JsonValue] = [{"type": "text", "text": evidence}]
        if call.image_url is not None:
            user_parts.append({"type": "image_url", "image_url": {"url": call.image_url}})
        prompt = call.prompt
        if call.task == "question_answer":
            schema = QuestionAnswerSuggestion.model_json_schema()
        elif call.task == "offer_summary":
            schema = OfferSummary.model_json_schema()
        elif call.task not in {"risk_assessment", "vision", "document_draft", "embeddings"}:
            schema = StructuredAnswer.model_json_schema()
        else:
            schema = None
        if schema is not None:
            prompt = (
                (prompt or "")
                + "\nThe response must satisfy this JSON schema: "
                + json.dumps(schema, ensure_ascii=False)
            )
        messages: list[JsonValue] = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_parts if call.image_url else evidence},
        ]
        payload = {
            "model": call.model,
            "messages": messages,
            "max_tokens": self._max_completion_tokens,
            "stream": False,
        }
        if self._request_json_output:
            payload["response_format"] = {"type": "json_object"}
            if self._reasoning_effort is not None:
                payload["reasoning"] = {"effort": self._reasoning_effort}
        response = await self._post("chat/completions", payload)
        return self._completion(response)

    async def _post(self, path: str, payload: dict[str, JsonValue]) -> bytes:
        for attempt in range(self._max_retries + 1):
            try:
                async with asyncio.timeout(self._timeout):
                    response = await self._client.post(path, json=payload)
            except TimeoutError, httpx.TimeoutException:
                failure = Failure.PROVIDER_TIMEOUT
            except httpx.TransportError:
                failure = Failure.PROVIDER_UNAVAILABLE
            else:
                if response.status_code == 200:
                    return response.content
                _LOG.info("model_provider operation=%s http_status=%d", path, response.status_code)
                if response.status_code in {401, 403}:
                    raise GatewayError(Failure.PROVIDER_AUTH)
                if response.status_code not in {202, 408, 429} and not response.is_server_error:
                    raise GatewayError(Failure.PROVIDER_REJECTED)
                if response.status_code == 202:
                    raise GatewayError(Failure.PROVIDER_TIMEOUT)
                failure = _RETRYABLE_STATUS.get(response.status_code, Failure.PROVIDER_UNAVAILABLE)

            if attempt == self._max_retries:
                raise GatewayError(failure)
            await asyncio.sleep(self._retry_delay * 2**attempt)

        raise GatewayError(Failure.PROVIDER_UNAVAILABLE)

    @staticmethod
    def _completion(response: bytes) -> tuple[str, JsonValue]:
        try:
            result = _Completion.model_validate_json(response)
            if len(result.choices) != 1 or result.choices[0].finish_reason != "stop":
                _LOG.warning(
                    "model_completion finish_reasons=%s",
                    [choice.finish_reason for choice in result.choices],
                )
                raise GatewayError(Failure.INVALID_PROVIDER_RESPONSE)
            return result.model, _json_object(result.choices[0].message.content)
        except ValidationError:
            raise GatewayError(Failure.INVALID_PROVIDER_RESPONSE) from None

    @staticmethod
    def _embeddings(response: bytes) -> tuple[str, JsonValue]:
        try:
            result = _Embeddings.model_validate_json(response)
        except ValidationError:
            raise GatewayError(Failure.INVALID_PROVIDER_RESPONSE) from None
        chunks = sorted(result.data, key=lambda chunk: chunk.index)
        if [chunk.index for chunk in chunks] != list(range(len(chunks))):
            raise GatewayError(Failure.INVALID_PROVIDER_RESPONSE)
        vectors: list[JsonValue] = [list(chunk.embedding) for chunk in chunks]
        return result.model, {"vectors": vectors}


def _json_object(content: str) -> JsonValue:
    """Accept a JSON object even when a chat model wraps it in prose or fences."""
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        return _JSON.validate_json(text)
    except ValidationError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise GatewayError(Failure.INVALID_PROVIDER_RESPONSE) from None
        try:
            return _JSON.validate_json(text[start : end + 1])
        except ValidationError:
            raise GatewayError(Failure.INVALID_PROVIDER_RESPONSE) from None


_RETRYABLE_STATUS = {
    408: Failure.PROVIDER_TIMEOUT,
    429: Failure.RATE_LIMIT,
    504: Failure.PROVIDER_TIMEOUT,
}
