import asyncio

from llm_quota import QuotaGuard

guard = QuotaGuard()


async def main() -> None:
    async with guard.limit("user:demo", max_requests=5) as quota:
        response = {"usage": {"input_tokens": 12, "output_tokens": 8}}
        quota.record(response, model="demo-model")
    print(await guard.aget_usage("user:demo"))


if __name__ == "__main__":
    asyncio.run(main())
