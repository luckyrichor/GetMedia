import asyncio

import httpx
import pytest
from fastapi import BackgroundTasks, FastAPI, Request
from pydantic import BaseModel
from starlette.responses import RedirectResponse

from getmedia import netguard
from getmedia.agent_exec import call_route
from getmedia.agent_gateway import ModelFailure, collect, completion
from getmedia.agent_tools import Tool


class Empty(BaseModel):
    pass


def test_pinned_connection_does_not_look_up_hostname_again(monkeypatch):
    seen = []

    def resolve(host, port):
        seen.append((host, port))
        return ["1.1.1.1"] if len(seen) == 1 else ["127.0.0.1"]

    monkeypatch.setattr(netguard, "_RESOLVER", resolve)
    request = []

    def handler(req):
        request.append(req)
        return httpx.Response(302, headers={"location": "https://localhost/private"})

    actual = httpx.AsyncClient

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return actual(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr("getmedia.agent_gateway.httpx.AsyncClient", client)
    with pytest.raises(ModelFailure, match="http_302"):
        asyncio.run(completion("https://provider.example/v1", "placeholder", {}, 1))
    assert seen == [("provider.example", 443)]
    assert request[0].url.host == "1.1.1.1"
    assert request[0].headers["host"] == request[0].extensions["sni_hostname"] == "provider.example"


@pytest.mark.parametrize("url", ["https://127.0.0.2", "https://169.254.169.254", "https://10.0.1.1"])
def test_blocked_model_paths(url):
    with pytest.raises(netguard.UnsafeUrl):
        asyncio.run(completion(url, "placeholder", {}, 1))


def test_truncated_model_stream_never_yields_tool():
    async def lines():
        yield 'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"x","arguments":"{"}}]}}]}'
        yield ""
    with pytest.raises(ModelFailure, match="model_incomplete"):
        asyncio.run(collect(lines()))


@pytest.mark.parametrize("path", ["/v2/extract", "/v2/creators/jobs"])
def test_route_returns_id_before_background_completion(path):
    async def test():
        app = FastAPI()
        blocked = asyncio.Event()
        finished = asyncio.Event()

        async def background():
            await blocked.wait()
            finished.set()

        @app.post(path, status_code=202)
        async def extract(request: Request, tasks: BackgroundTasks):
            assert request.headers["X-GetMedia-Via"] == "agent"
            assert request.headers["X-GetMedia-Session"] == "placeholder"
            assert "authorization" not in request.headers
            tasks.add_task(background)
            return {"id": "job_test", "other": "should be omitted"}

        spec = Tool("start_job", "start job", Empty, "full", "write", "extract", "POST", path,
                    long_running=True, timeout=.25)
        result = await call_route(app, spec, {}, {"X-GetMedia-Session": "placeholder", "Authorization": "ignored"})
        assert result["ok"] and result["data"] == {"job_id": "job_test"}
        assert not finished.is_set()
        blocked.set()
        await asyncio.wait_for(finished.wait(), 1)
        await asyncio.gather(*app.state.agent_background)

    asyncio.run(test())


def test_route_scrubs_and_bounds_and_does_not_follow_redirects():
    app = FastAPI()

    @app.get("/v2/items")
    async def read():
        return {"next_seq": 12, "items": ["Z" * 5000] * 10, "api_key": "never-return-this"}

    @app.get("/v2/redirect")
    async def redirect():
        return RedirectResponse("/v2/items")

    def spec(path):
        return Tool("sample_get", "read", Empty, "full", "read", "samples", "GET", path)

    result = asyncio.run(call_route(app, spec("/v2/items"), {}, {}))
    assert result["data"]["truncated"] and result["data"]["next_cursor"] == 12
    assert len(str(result)) < 8000 and "never-return-this" not in str(result)
    assert asyncio.run(call_route(app, spec("/v2/redirect"), {}, {}))["status"] == 307


def test_route_times_out():
    app = FastAPI()

    @app.get("/v2/wait")
    async def wait():
        await asyncio.sleep(1)
        return {}

    tool = Tool("sample_wait", "wait", Empty, "full", "read", "samples", "GET", "/v2/wait", timeout=.01)
    assert asyncio.run(call_route(app, tool, {}, {}))["code"] == "tool_timeout"


def test_deepseek_tools_request_disables_reasoning_replay(open_reg, monkeypatch):
    from dataclasses import replace

    from getmedia.agent_gateway import Reply
    from getmedia.agent_model import ModelBrain

    settings = replace(open_reg.settings, llm_models=("deepseek-flash",), llm_api_key="fixture")
    brain = ModelBrain(settings, open_reg.app.state.engine, open_reg.clock)
    requests = []

    async def capture(base, key, body, timeout):
        requests.append(body)
        return Reply(text="fixture", finish="stop")

    monkeypatch.setattr("getmedia.agent_model.completion", capture)
    tools = [{"type": "function", "function": {"name": "sample", "description": "fixture", "parameters": {}}}]
    result = asyncio.run(brain.stream("fixture-user", [{"role": "user", "content": "fixture"}],
                                      tools, 200, lambda: True, lambda *_: None))
    assert result.finish == "stop"
    assert requests[0]["thinking"] == {"type": "disabled"}
    assert requests[0]["tools"] == tools
