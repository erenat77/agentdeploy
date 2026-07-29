"""
Unit tests for AgentDeploy SDK core.
Run: pytest tests/ -v
"""

from pathlib import Path

import pytest


class MockCompiledStateGraph:
    async def ainvoke(self, input, config=None):
        return {"result": input}


class MockCrew:
    def kickoff(self, inputs=None):
        return "crew result"


class MockOpenAIAgent:
    pass


def _make_langgraph():
    obj = MockCompiledStateGraph()
    type(obj).__name__ = "CompiledStateGraph"
    type(obj).__module__ = "langgraph.graph.state"
    return obj


def _make_crewai():
    obj = MockCrew()
    type(obj).__name__ = "Crew"
    type(obj).__module__ = "crewai.crew"
    return obj


def _make_openai_agent():
    obj = MockOpenAIAgent()
    type(obj).__module__ = "openai.agents"
    return obj


class TestAgentApp:
    def test_wrap_langgraph_detects_framework(self):
        from agentdeploy import AgentApp

        app = AgentApp("test-app").wrap(_make_langgraph())
        assert app._adapter.framework_name == "langgraph"

    def test_wrap_crewai_detects_framework(self):
        from agentdeploy import AgentApp

        app = AgentApp("test-app").wrap(_make_crewai())
        assert app._adapter.framework_name == "crewai"

    def test_wrap_callable_fallback(self):
        from agentdeploy import AgentApp

        async def my_agent(x):
            return x

        app = AgentApp("test-app").wrap(my_agent)
        assert app._adapter.framework_name == "callable"

    def test_env_sets_plain_value(self):
        from agentdeploy import AgentApp

        app = AgentApp("test-app").wrap(_make_langgraph())
        app.env("LOG_LEVEL", "DEBUG")
        assert app._env["LOG_LEVEL"] == "DEBUG"

    def test_env_from_secret(self):
        from agentdeploy import AgentApp

        app = AgentApp("test-app").wrap(_make_langgraph())
        app.env("API_KEY", from_secret="my-secret")
        assert "my-secret" in app._secrets
        assert app._env["API_KEY"] == "secret:my-secret"

    def test_resources(self):
        from agentdeploy import AgentApp

        app = AgentApp("test-app").wrap(_make_langgraph())
        app.resources(memory_mb=4096, timeout_seconds=600)
        assert app._memory_mb == 4096
        assert app._timeout_seconds == 600

    def test_deploy_raises_without_wrap(self):
        from agentdeploy import AgentApp, deploy

        app = AgentApp("test-app")
        with pytest.raises(ValueError, match="no wrapped agent"):
            deploy(app)

    def test_repr(self):
        from agentdeploy import AgentApp

        app = AgentApp("my-agent").wrap(_make_langgraph())
        assert "langgraph" in repr(app)
        assert "my-agent" in repr(app)


class TestKubernetesTarget:
    def _make_app(self):
        from agentdeploy import AgentApp

        return (
            AgentApp("test-agent", version="1.0.0")
            .wrap(_make_langgraph())
            .env("LOG_LEVEL", "INFO")
            .env("SECRET_KEY", from_secret="test-secret")
            .resources(memory_mb=2048)
        )

    def test_build_creates_files(self, tmp_path):
        from agentdeploy import deploy

        app = self._make_app()
        (
            deploy(app)
            .to_kubernetes(namespace="test", image="test-agent:1.0.0")
            .with_output_dir(str(tmp_path))
            .build()
        )
        base = tmp_path / "test-agent"
        assert (base / "Dockerfile").exists()
        assert (base / "server.py").exists()
        assert (base / "k8s" / "deployment.yaml").exists()
        assert (base / "k8s" / "service.yaml").exists()
        assert (base / "k8s" / "hpa.yaml").exists()
        assert (base / "k8s" / "secret.yaml").exists()
        assert (base / "k8s" / "kustomization.yaml").exists()

    def test_deployment_yaml_has_correct_name(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        app = self._make_app()
        (deploy(app).to_kubernetes(namespace="prod").with_output_dir(str(tmp_path)).build())
        dep = yaml.safe_load((tmp_path / "test-agent" / "k8s" / "deployment.yaml").read_text())
        assert dep["metadata"]["name"] == "test-agent"
        assert dep["metadata"]["namespace"] == "prod"

    def test_hpa_respects_autoscale_config(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        app = self._make_app()
        (
            deploy(app)
            .to_kubernetes()
            .with_autoscale(min=2, max=20, cpu_percent=50)
            .with_output_dir(str(tmp_path))
            .build()
        )
        hpa = yaml.safe_load((tmp_path / "test-agent" / "k8s" / "hpa.yaml").read_text())
        assert hpa["spec"]["minReplicas"] == 2
        assert hpa["spec"]["maxReplicas"] == 20

    def test_dockerfile_contains_pip_extras(self, tmp_path):
        from agentdeploy import deploy

        app = self._make_app()
        (deploy(app).to_kubernetes().with_output_dir(str(tmp_path)).build())
        dockerfile = (tmp_path / "test-agent" / "Dockerfile").read_text()
        assert "langgraph" in dockerfile
        assert "langchain-core" in dockerfile

    def test_dockerfile_uses_urllib_healthcheck_not_curl(self, tmp_path):
        """Generated image should not need curl — stdlib urllib instead."""
        from agentdeploy import deploy

        app = self._make_app()
        deploy(app).to_kubernetes().with_output_dir(str(tmp_path)).build()
        dockerfile = (tmp_path / "test-agent" / "Dockerfile").read_text()
        assert "curl" not in dockerfile
        assert "apt-get" not in dockerfile
        assert "urllib.request" in dockerfile
        assert "HEALTHCHECK" in dockerfile

    def test_build_result_has_next_steps(self, tmp_path):
        from agentdeploy import deploy

        app = self._make_app()
        result = (
            deploy(app).to_kubernetes(image="myimg:latest").with_output_dir(str(tmp_path)).build()
        )
        assert len(result.next_steps) >= 4
        assert any("kubectl apply" in s for s in result.next_steps)


class TestDockerComposeTarget:
    def test_build_creates_compose_file(self, tmp_path):
        from agentdeploy import AgentApp, deploy

        app = AgentApp("compose-agent").wrap(_make_crewai())
        result = deploy(app).to_docker_compose(output_dir=str(tmp_path)).build()
        assert Path(result.compose_path).exists()

    def test_redis_sidecar_added(self, tmp_path):
        import yaml

        from agentdeploy import AgentApp, deploy

        app = AgentApp("compose-agent").wrap(_make_crewai())
        result = deploy(app).to_docker_compose(output_dir=str(tmp_path)).with_redis().build()
        compose = yaml.safe_load(Path(result.compose_path).read_text())
        assert "redis" in compose["services"]

    def test_compose_healthcheck_uses_python_not_curl(self, tmp_path):
        """Compose healthcheck should use stdlib urllib via python -c, not curl."""
        import yaml

        from agentdeploy import AgentApp, deploy

        app = AgentApp("compose-agent").wrap(_make_crewai())
        result = deploy(app).to_docker_compose(output_dir=str(tmp_path)).build()
        compose = yaml.safe_load(Path(result.compose_path).read_text())
        test = compose["services"]["compose-agent"]["healthcheck"]["test"]
        assert test[0:3] == ["CMD", "python", "-c"]
        assert "urllib.request" in test[3]
        assert "curl" not in " ".join(test)


class TestLambdaTarget:
    def _make_app(self):
        from agentdeploy import AgentApp

        return AgentApp("lambda-agent").wrap(_make_langgraph())

    def test_build_rejects_missing_role_arn(self):
        from agentdeploy import deploy

        with pytest.raises(ValueError, match="role_arn"):
            deploy(self._make_app()).to_lambda().build()

    def test_build_rejects_malformed_role_arn(self):
        from agentdeploy import deploy

        with pytest.raises(ValueError, match="arn:aws:iam::"):
            deploy(self._make_app()).to_lambda(role_arn="not-an-arn").build()

    def test_build_writes_role_arn_into_sam_template(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        arn = "arn:aws:iam::123456789012:role/lambda-exec"
        deploy(self._make_app()).to_lambda(role_arn=arn).with_output_dir(str(tmp_path)).build()
        sam = yaml.safe_load((tmp_path / "lambda-agent" / "template.yaml").read_text())
        role = sam["Resources"]["lambdaagent"]["Properties"]["Role"]
        assert role == arn
        assert "FILL_IN" not in role


class TestAdapterDetection:
    """Regression tests for module-substring false positives in adapter detection."""

    def test_langchain_agents_not_misdetected_as_openai(self):
        from agentdeploy.adapters.registry import AdapterRegistry

        class FakeLangChainAgent:
            def __call__(self, *a, **kw):  # real LC agents are callable
                return None

        FakeLangChainAgent.__module__ = "langchain.agents.tool_calling"

        adapter = AdapterRegistry.detect(FakeLangChainAgent())
        assert adapter.framework_name == "callable"

    def test_llama_index_agent_not_misdetected_as_openai(self):
        from agentdeploy.adapters.registry import AdapterRegistry

        class FakeLlamaIndexAgent:
            def __call__(self, *a, **kw):
                return None

        # contains both "openai" and "agent" substrings — the old code matched this
        FakeLlamaIndexAgent.__module__ = "llama_index.agent.openai_runner"

        adapter = AdapterRegistry.detect(FakeLlamaIndexAgent())
        assert adapter.framework_name == "callable"

    def test_real_openai_agent_still_detected(self):
        from agentdeploy.adapters.registry import AdapterRegistry

        class Agent:
            pass

        Agent.__module__ = "agents"
        adapter = AdapterRegistry.detect(Agent())
        assert adapter.framework_name == "openai-agents"

    def test_openai_agents_submodule_detected(self):
        from agentdeploy.adapters.registry import AdapterRegistry

        class Agent:
            pass

        Agent.__module__ = "openai.agents.runner"
        adapter = AdapterRegistry.detect(Agent())
        assert adapter.framework_name == "openai-agents"


class TestCanaryRollout:
    def _make_app(self, name: str = "canary-agent"):
        from agentdeploy import AgentApp

        return AgentApp(name).wrap(_make_langgraph()).resources(memory_mb=1024)

    def test_canary_generates_two_deployments_not_one(self, tmp_path):
        from agentdeploy import deploy

        (
            deploy(self._make_app())
            .to_kubernetes(image="my-agent:0.2.0")
            .with_replicas(10)
            .with_canary(percent=10, stable_image="my-agent:0.1.0")
            .with_output_dir(str(tmp_path))
            .build()
        )
        k8s = tmp_path / "canary-agent" / "k8s"
        assert (k8s / "deployment-stable.yaml").exists()
        assert (k8s / "deployment-canary.yaml").exists()
        assert not (k8s / "deployment.yaml").exists()

    def test_native_replica_split(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        (
            deploy(self._make_app())
            .to_kubernetes(image="my-agent:0.2.0")
            .with_replicas(10)
            .with_canary(percent=10, stable_image="my-agent:0.1.0")
            .with_output_dir(str(tmp_path))
            .build()
        )
        k8s = tmp_path / "canary-agent" / "k8s"
        stable = yaml.safe_load((k8s / "deployment-stable.yaml").read_text())
        canary = yaml.safe_load((k8s / "deployment-canary.yaml").read_text())
        assert stable["spec"]["replicas"] == 9
        assert canary["spec"]["replicas"] == 1

    def test_deployment_selectors_are_disjoint_and_service_is_broad(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        (
            deploy(self._make_app())
            .to_kubernetes(image="my-agent:0.2.0")
            .with_replicas(4)
            .with_canary(percent=25, stable_image="my-agent:0.1.0")
            .with_output_dir(str(tmp_path))
            .build()
        )
        k8s = tmp_path / "canary-agent" / "k8s"
        stable = yaml.safe_load((k8s / "deployment-stable.yaml").read_text())
        canary = yaml.safe_load((k8s / "deployment-canary.yaml").read_text())
        svc = yaml.safe_load((k8s / "service.yaml").read_text())
        stable_sel = stable["spec"]["selector"]["matchLabels"]
        canary_sel = canary["spec"]["selector"]["matchLabels"]
        assert stable_sel != canary_sel
        assert "track" in stable_sel
        assert "track" in canary_sel
        assert "track" not in svc["spec"]["selector"]

    def test_istio_strategy_generates_mesh_files(self, tmp_path):
        from agentdeploy import deploy

        (
            deploy(self._make_app())
            .to_kubernetes(image="my-agent:0.2.0")
            .with_replicas(4)
            .with_canary(percent=20, stable_image="my-agent:0.1.0", strategy="istio")
            .with_output_dir(str(tmp_path))
            .build()
        )
        k8s = tmp_path / "canary-agent" / "k8s"
        assert (k8s / "destination-rule.yaml").exists()
        assert (k8s / "virtual-service.yaml").exists()

    def test_native_strategy_does_not_generate_mesh_files(self, tmp_path):
        from agentdeploy import deploy

        (
            deploy(self._make_app())
            .to_kubernetes(image="my-agent:0.2.0")
            .with_replicas(4)
            .with_canary(percent=20, stable_image="my-agent:0.1.0", strategy="native")
            .with_output_dir(str(tmp_path))
            .build()
        )
        k8s = tmp_path / "canary-agent" / "k8s"
        assert not (k8s / "destination-rule.yaml").exists()
        assert not (k8s / "virtual-service.yaml").exists()

    def test_with_canary_validation(self):
        from agentdeploy import deploy

        app = self._make_app()
        with pytest.raises(ValueError, match="percent"):
            deploy(app).to_kubernetes(image="img:new").with_canary(
                percent=0, stable_image="img:old"
            )
        with pytest.raises(ValueError, match="percent"):
            deploy(app).to_kubernetes(image="img:new").with_canary(
                percent=100, stable_image="img:old"
            )
        with pytest.raises(ValueError, match="stable_image"):
            deploy(app).to_kubernetes(image="img:new").with_canary(percent=10, stable_image="")
        with pytest.raises(ValueError, match="strategy"):
            deploy(app).to_kubernetes(image="img:new").with_canary(
                percent=10, stable_image="img:old", strategy="linkerd"
            )

    def test_canary_next_steps_include_promote_and_rollback(self, tmp_path):
        from agentdeploy import deploy

        result = (
            deploy(self._make_app())
            .to_kubernetes(image="my-agent:0.2.0")
            .with_replicas(10)
            .with_canary(percent=10, stable_image="my-agent:0.1.0")
            .with_output_dir(str(tmp_path))
            .build()
        )
        steps_text = " ".join(result.next_steps).lower()
        assert "promote" in steps_text
        assert "rollback" in steps_text


class TestBudgetGuard:
    def test_active_model_returns_preferred_under_budget(self):
        from agentdeploy import BudgetGuard

        guard = BudgetGuard(limit_usd=10.00, on_exceed="swap", fallback_model="gpt-4o-mini")
        assert guard.active_model("gpt-4o") == "gpt-4o"

    def test_active_model_returns_fallback_when_exceeded(self):
        from agentdeploy import BudgetGuard

        guard = BudgetGuard(limit_usd=1.00, on_exceed="swap", fallback_model="gpt-4o-mini")
        guard.record(1.50)
        assert guard.active_model("gpt-4o") == "gpt-4o-mini"

    def test_active_model_raises_when_exceeded_pause(self):
        from agentdeploy import BudgetExceededError, BudgetGuard

        guard = BudgetGuard(limit_usd=1.00, on_exceed="pause")
        guard.record(1.01)
        with pytest.raises(BudgetExceededError):
            guard.active_model("gpt-4o")

    def test_record_accumulates_spend(self):
        from agentdeploy import BudgetGuard

        guard = BudgetGuard(limit_usd=10.00)
        guard.record(1.50)
        guard.record(2.25)
        assert abs(guard.spent_usd - 3.75) < 1e-9
        assert abs(guard.remaining_usd - 6.25) < 1e-9

    def test_alert_fires_once_at_threshold(self, monkeypatch):
        from agentdeploy import BudgetGuard

        calls = []
        monkeypatch.setattr("httpx.post", lambda url, **kw: calls.append((url, kw)))
        guard = BudgetGuard(
            limit_usd=10.00,
            alert_at_pct=80,
            alert_webhook="https://example.com/alert",
        )
        guard.record(7.00)  # 70% — no alert yet
        assert len(calls) == 0
        guard.record(1.50)  # 85% — alert fires
        assert len(calls) == 1
        guard.record(1.00)  # 95% — no second alert
        assert len(calls) == 1

    def test_alert_payload_contains_spend_info(self, monkeypatch):
        from agentdeploy import BudgetGuard

        payloads = []
        monkeypatch.setattr("httpx.post", lambda url, json=None, **kw: payloads.append(json))
        guard = BudgetGuard(
            limit_usd=10.00,
            alert_at_pct=80,
            alert_webhook="https://example.com/alert",
        )
        guard.record(9.00)
        assert payloads[0]["event"] == "budget_alert"
        assert payloads[0]["spent_usd"] == 9.0
        assert payloads[0]["limit_usd"] == 10.0

    def test_validation_rejects_bad_inputs(self):
        from agentdeploy import BudgetGuard

        with pytest.raises(ValueError, match="on_exceed"):
            BudgetGuard(limit_usd=10.0, on_exceed="ignore")
        with pytest.raises(ValueError, match="fallback_model"):
            BudgetGuard(limit_usd=10.0, on_exceed="swap", fallback_model="")
        with pytest.raises(ValueError, match="alert_at_pct"):
            BudgetGuard(limit_usd=10.0, alert_at_pct=0)
        with pytest.raises(ValueError, match="limit_usd"):
            BudgetGuard(limit_usd=-1.0)

    @pytest.mark.asyncio
    async def test_telemetry_records_budget_after_span(self):
        from agentdeploy import BudgetGuard, Telemetry

        guard = BudgetGuard(limit_usd=10.00, on_exceed="swap", fallback_model="gpt-4o-mini")
        telemetry = Telemetry("test-svc", enabled=False, budget=guard)

        async with telemetry.trace("invoke") as span:
            span.set_tokens(prompt=1000, completion=500, model="gpt-4o")

        # gpt-4o: 1000 * 0.005/1000 + 500 * 0.015/1000 = 0.005 + 0.0075 = 0.0125
        assert guard.spent_usd > 0
        assert abs(guard.spent_usd - 0.0125) < 1e-9

    @pytest.mark.asyncio
    async def test_telemetry_records_budget_on_exception(self):
        from agentdeploy import BudgetGuard, Telemetry

        guard = BudgetGuard(limit_usd=10.00)
        telemetry = Telemetry("test-svc", enabled=False, budget=guard)

        with pytest.raises(ValueError):
            async with telemetry.trace("invoke") as span:
                span.set_tokens(prompt=500, completion=200, model="gpt-4o-mini")
                raise ValueError("agent failed")

        assert guard.spent_usd > 0  # cost still recorded even on failure


class TestHITLGate:
    @pytest.mark.asyncio
    async def test_console_approve(self, monkeypatch):
        from agentdeploy import HITLDecision, HITLGate

        monkeypatch.setattr("builtins.input", lambda _: "approve")
        gate = HITLGate(console_fallback=True)
        result = await gate.checkpoint({"key": "value"}, description="test")
        assert result.decision == HITLDecision.APPROVE

    @pytest.mark.asyncio
    async def test_console_reject(self, monkeypatch):
        from agentdeploy import HITLDecision, HITLGate

        monkeypatch.setattr("builtins.input", lambda _: "reject")
        gate = HITLGate(console_fallback=True)
        result = await gate.checkpoint("state", description="test")
        assert result.decision == HITLDecision.REJECT

    @pytest.mark.asyncio
    async def test_no_channel_auto_approves(self):
        from agentdeploy import HITLDecision, HITLGate

        gate = HITLGate(console_fallback=False)
        result = await gate.checkpoint("state")
        assert result.decision == HITLDecision.APPROVE


class TestTelemetry:
    @pytest.mark.asyncio
    async def test_trace_context_manager(self):
        from agentdeploy import Telemetry

        telemetry = Telemetry("test-service", enabled=False)
        async with telemetry.trace("test-op", input="hello") as span:
            span.set_tokens(prompt=100, completion=50, model="gpt-4o-mini")
            assert span.elapsed_ms >= 0

    @pytest.mark.asyncio
    async def test_trace_captures_exceptions(self):
        from agentdeploy import Telemetry

        telemetry = Telemetry("test-service", enabled=False)
        with pytest.raises(ValueError):
            async with telemetry.trace("failing-op"):
                raise ValueError("test error")
