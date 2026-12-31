"""Multi-token rotation pool with cooldown and exhaustion management."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass


class AllTokensExhaustedError(RuntimeError):
    """Raised when every configured token is exhausted or invalid."""


@dataclass
class TokenSlot:
    index: int
    token: str
    invalid: bool = False
    exhausted: bool = False
    cooldown_until: float = 0.0
    success_count: int = 0

    @property
    def mask(self) -> str:
        if len(self.token) >= 10:
            return f"#{self.index + 1}({self.token[:4]}...{self.token[-4:]})"
        return f"#{self.index + 1}(***)"

    def is_available(self, now: float) -> bool:
        return not self.invalid and not self.exhausted and now >= self.cooldown_until


class TokenPool:
    """Thread/coroutine-safe round-robin pool for PaddleOCR access tokens."""

    def __init__(self, tokens: list[str], *, default_cooldown_sec: float = 60.0) -> None:
        cleaned = [t.strip() for t in tokens if t and t.strip()]
        if not cleaned:
            raise ValueError("未配置任何可用的 PaddleOCR 访问令牌。")
        self._slots = [TokenSlot(index=i, token=t) for i, t in enumerate(cleaned)]
        self._default_cooldown_sec = default_cooldown_sec
        self._cursor = 0
        self._lock = asyncio.Lock()

    @property
    def all_tokens(self) -> list[str]:
        return [s.token for s in self._slots]

    @property
    def count(self) -> int:
        return len(self._slots)

    async def acquire(self) -> TokenSlot:
        """Acquire the next available token, waiting if all live tokens are only cooling down."""
        while True:
            wait_sec = 0.0
            async with self._lock:
                now = time.monotonic()
                n = len(self._slots)
                for offset in range(n):
                    idx = (self._cursor + offset) % n
                    slot = self._slots[idx]
                    if slot.is_available(now):
                        self._cursor = (idx + 1) % n
                        return slot

                cooling = [
                    s.cooldown_until - now
                    for s in self._slots
                    if not s.invalid and not s.exhausted and s.cooldown_until > now
                ]
                if not cooling:
                    raise AllTokensExhaustedError(
                        "全部 PaddleOCR 访问令牌均已耗尽或失效，请更换/新增令牌或次日重试。"
                    )
                wait_sec = max(0.05, min(cooling))
            await asyncio.sleep(wait_sec)

    async def mark_success(self, slot: TokenSlot) -> None:
        async with self._lock:
            slot.success_count += 1
            slot.cooldown_until = 0.0

    async def mark_cooldown(self, slot: TokenSlot, seconds: float | None = None) -> None:
        dur = self._default_cooldown_sec if seconds is None else max(0.05, seconds)
        async with self._lock:
            slot.cooldown_until = time.monotonic() + dur

    async def mark_exhausted(self, slot: TokenSlot) -> None:
        async with self._lock:
            slot.exhausted = True

    async def mark_invalid(self, slot: TokenSlot) -> None:
        async with self._lock:
            slot.invalid = True

    def summary(self) -> list[dict[str, object]]:
        now = time.monotonic()
        return [
            {
                "token": s.mask,
                "invalid": s.invalid,
                "exhausted": s.exhausted,
                "cooling_sec": round(max(0.0, s.cooldown_until - now), 1),
                "success_count": s.success_count,
            }
            for s in self._slots
        ]
