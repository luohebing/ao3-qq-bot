from __future__ import annotations

import asyncio

import httpx


class MihomoClient:
    def __init__(
        self,
        api_url: str,
        secret: str | None,
        selector_group: str | None = None,
        auto_group: str | None = None,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {secret}"} if secret and not secret.startswith("<") else {}
        self.selector_group = selector_group
        self.auto_group = auto_group

    async def recover_ao3_route(self, health_url: str | None = None) -> str | None:
        """Select the quickest configured candidate that actually reaches AO3."""
        if not self.headers or not self.selector_group or not self.auto_group:
            return None
        # Test the endpoint the bot actually needs; an AO3 homepage response
        # alone can be healthy while tag pages still fail at Cloudflare.
        health_url = health_url or (
            "https://archiveofourown.org/tags/"
            "Akiyama%20Mizuki*s*Shinonome%20Ena/works?page=1"
            "&work_search%5Bsort_column%5D=revised_at"
        )
        timeout = httpx.Timeout(20, connect=5)
        async with httpx.AsyncClient(trust_env=False, timeout=timeout, headers=self.headers) as client:
            response = await client.get(f"{self.api_url}/proxies/{self.auto_group}")
            response.raise_for_status()
            candidates = response.json().get("all", [])
            if not candidates:
                return None

            semaphore = asyncio.Semaphore(5)

            async def test_candidate(name: str) -> tuple[str, int] | None:
                async with semaphore:
                    try:
                        result = await client.get(
                            f"{self.api_url}/proxies/{name}/delay",
                            params={"url": health_url, "timeout": 10_000, "expected": "200-299"},
                        )
                        if not result.is_success:
                            return None
                        delay = result.json().get("delay")
                        return (name, delay) if isinstance(delay, int) and delay > 0 else None
                    except httpx.HTTPError:
                        return None

            healthy = [result for result in await asyncio.gather(*(test_candidate(name) for name in candidates)) if result]
            if not healthy:
                return None
            selected, _ = min(healthy, key=lambda result: result[1])
            selector = await client.get(f"{self.api_url}/proxies/{self.selector_group}")
            selector.raise_for_status()
            if selected not in selector.json().get("all", []):
                return None
            response = await client.put(
                f"{self.api_url}/proxies/{self.selector_group}", json={"name": selected}
            )
            response.raise_for_status()
            return selected
