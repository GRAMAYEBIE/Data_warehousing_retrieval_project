"""Settings from the environment. No secret is stored in code."""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_name: str
    reader_password: str  # ai_reader: SELECT on analytics and semantic, read-only, 10 s
    audit_password: str  # ai_audit_writer: INSERT on ops.ai_audit_log only
    ollama_url: str
    model: str
    prompt_variant: str
    api_token: str
    max_rows: int
    llm_timeout_s: float
    llm_threads: int  # 0: Ollama decides
    llm_keep_alive: str  # "-1": keep the model loaded
    llm_output_mode: str  # schema | json | free (see Ollama.structured)
    llm_concurrency: int  # model calls at the same time: 1 on a CPU, more on a GPU
    superset_url: str
    superset_user: str
    superset_password: str
    rag: bool = True  # retrieval of named values and similar examples for the planner
    # (name, token) of every client allowed: the web interface (API_TOKEN) and API_TOKENS
    api_clients: tuple[tuple[str, str], ...] = ()

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            db_host=os.environ.get("PGHOST", "postgres"),
            db_name=os.environ.get("PGDATABASE", "warehouse"),
            reader_password=os.environ["AI_READER_PASSWORD"],
            audit_password=os.environ["AI_AUDIT_WRITER_PASSWORD"],
            ollama_url=os.environ.get("OLLAMA_URL", "http://ollama:11434").rstrip("/"),
            model=os.environ.get("OLLAMA_MODEL", "qwen2.5:3b"),
            prompt_variant=os.environ.get("PROMPT_VARIANT", "v3_structured_examples"),
            api_token=os.environ["API_TOKEN"],
            api_clients=parse_clients(os.environ["API_TOKEN"], os.environ.get("API_TOKENS", "")),
            max_rows=int(os.environ.get("ASSISTANT_MAX_ROWS", "5000")),
            llm_timeout_s=float(os.environ.get("LLM_TIMEOUT_S", "600")),
            llm_threads=int(os.environ.get("OLLAMA_NUM_THREAD", "0")),
            llm_keep_alive=os.environ.get("OLLAMA_KEEP_ALIVE", "-1"),
            llm_output_mode=os.environ.get("LLM_OUTPUT_MODE", "free"),
            llm_concurrency=int(os.environ.get("LLM_MAX_CONCURRENCY", "1")),
            rag=os.environ.get("ASSISTANT_RAG", "true").lower() == "true",
            superset_url=os.environ.get("SUPERSET_URL", "http://superset:8088").rstrip("/"),
            superset_user=os.environ.get("SUPERSET_AI_USER", "ai_builder"),
            superset_password=os.environ.get("SUPERSET_AI_PASSWORD", ""),
        )


def parse_clients(web_token: str, extra: str) -> tuple[tuple[str, str], ...]:
    """(name, token) of each client: "web" (the interface, API_TOKEN) and API_TOKENS, written
    "name:token,name:token", one per person or application. A client loses its access when
    its entry is removed; every answer records the client that asked (ops.ai_audit_log)."""
    clients = [("web", web_token)]
    for item in filter(None, (part.strip() for part in extra.split(","))):
        name, sep, token = item.partition(":")
        if not sep or not name.strip() or len(token) < 16:
            raise ValueError(f"API_TOKENS: {name!r} must be name:token, token of 16+ characters")
        clients.append((name.strip(), token))
    names = [n for n, _ in clients]
    if len(set(names)) != len(names):
        raise ValueError("API_TOKENS: client names must be unique")
    return tuple(clients)


def client_for(token: str, clients: tuple[tuple[str, str], ...]) -> str | None:
    """The name of the client holding `token`; every token is compared, in constant time."""
    found = None
    for name, expected in clients:
        if hmac.compare_digest(token.encode(), expected.encode()):
            found = name
    return found
