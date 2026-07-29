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

    @pytest.mark.asyncio
    async def test_cost_usd_is_none_for_unknown_model(self):
        from agentdeploy import Telemetry

        telemetry = Telemetry("test-service", enabled=False)
        async with telemetry.trace("invoke") as span:
            span.set_tokens(prompt=100, completion=50, model="unknown-model-xyz")
            assert span.cost_usd is None

    @pytest.mark.asyncio
    async def test_set_attribute_and_record_exception_no_span(self):
        from agentdeploy import Telemetry

        telemetry = Telemetry("test-service", enabled=False)
        async with telemetry.trace("invoke") as span:
            span.set_attribute("custom.key", "value")
            span.record_exception(ValueError("test"))

    @pytest.mark.asyncio
    async def test_otel_span_path_with_mock_tracer(self, monkeypatch):
        """Cover the OTel-enabled code path by injecting a mock tracer."""
        from contextlib import contextmanager
        from unittest.mock import MagicMock

        import agentdeploy.core.observability as obs_module

        mock_span = MagicMock()
        mock_tracer = MagicMock()

        @contextmanager
        def fake_start_as_current_span(name):
            yield mock_span

        mock_tracer.start_as_current_span.side_effect = fake_start_as_current_span

        original_available = obs_module.OTEL_AVAILABLE
        try:
            obs_module.OTEL_AVAILABLE = True
            from agentdeploy import Telemetry

            telemetry = Telemetry("otel-svc", enabled=False)
            telemetry._tracer = mock_tracer
            telemetry.enabled = True

            async with telemetry.trace("invoke", agent_name="my-agent", framework="langgraph") as span:
                span.set_tokens(prompt=200, completion=100, model="gpt-4o-mini")
                span.set_attribute("custom.field", "val")
                span.record_exception(ValueError("boom"))
        finally:
            obs_module.OTEL_AVAILABLE = original_available

        mock_span.set_attribute.assert_called()
        mock_span.record_exception.assert_called()

    @pytest.mark.asyncio
    async def test_otel_span_path_exception_reraises(self, monkeypatch):
        """Exceptions are re-raised after recording in the OTel path."""
        from contextlib import contextmanager
        from unittest.mock import MagicMock

        import agentdeploy.core.observability as obs_module

        mock_span = MagicMock()
        mock_tracer = MagicMock()

        @contextmanager
        def fake_start_as_current_span(name):
            yield mock_span

        mock_tracer.start_as_current_span.side_effect = fake_start_as_current_span

        original_available = obs_module.OTEL_AVAILABLE
        try:
            obs_module.OTEL_AVAILABLE = True
            from agentdeploy import Telemetry

            telemetry = Telemetry("otel-svc", enabled=False)
            telemetry._tracer = mock_tracer
            telemetry.enabled = True

            with pytest.raises(RuntimeError):
                async with telemetry.trace("failing") as span:
                    span.set_tokens(prompt=50, completion=10, model="gpt-4o-mini")
                    raise RuntimeError("oops")
        finally:
            obs_module.OTEL_AVAILABLE = original_available


class TestCloudRunTarget:
    def _make_app(self, name: str = "cloud-agent"):
        from agentdeploy import AgentApp

        return (
            AgentApp(name, version="1.0.0")
            .wrap(_make_langgraph())
            .env("API_KEY", "secret-val")
            .resources(memory_mb=512, timeout_seconds=120)
        )

    def test_build_creates_files(self, tmp_path):
        from agentdeploy.targets.cloud_run import CloudRunTarget

        app = self._make_app()
        result = (
            CloudRunTarget(app, project="my-project", region="us-east1")
            .with_output_dir(str(tmp_path))
            .build()
        )
        out = Path(result.output_dir)
        assert (out / "Dockerfile").exists()
        assert (out / "server.py").exists()
        assert (out / "service.yaml").exists()

    def test_build_image_contains_project(self, tmp_path):
        from agentdeploy.targets.cloud_run import CloudRunTarget

        app = self._make_app()
        result = (
            CloudRunTarget(app, project="myproject", region="us-central1")
            .with_output_dir(str(tmp_path))
            .build()
        )
        assert "myproject" in result.image
        assert "cloud-agent" in result.image

    def test_build_next_steps_contain_gcloud_commands(self, tmp_path):
        from agentdeploy.targets.cloud_run import CloudRunTarget

        app = self._make_app()
        result = (
            CloudRunTarget(app, project="proj", region="us-central1")
            .with_output_dir(str(tmp_path))
            .build()
        )
        steps = " ".join(result.next_steps)
        assert "gcloud builds submit" in steps
        assert "gcloud run services replace" in steps

    def test_with_scaling_sets_fields(self, tmp_path):
        import yaml

        from agentdeploy.targets.cloud_run import CloudRunTarget

        app = self._make_app()
        result = (
            CloudRunTarget(app, project="proj")
            .with_scaling(min_instances=2, max_instances=20, concurrency=50)
            .with_output_dir(str(tmp_path))
            .build()
        )
        svc = yaml.safe_load((Path(result.output_dir) / "service.yaml").read_text())
        annotations = svc["spec"]["template"]["metadata"]["annotations"]
        assert annotations["autoscaling.knative.dev/minScale"] == "2"
        assert annotations["autoscaling.knative.dev/maxScale"] == "20"
        spec = svc["spec"]["template"]["spec"]
        assert spec["containerConcurrency"] == 50

    def test_service_manifest_contains_env_vars(self, tmp_path):
        import yaml

        from agentdeploy.targets.cloud_run import CloudRunTarget

        app = self._make_app()
        result = (
            CloudRunTarget(app, project="proj")
            .with_output_dir(str(tmp_path))
            .build()
        )
        svc = yaml.safe_load((Path(result.output_dir) / "service.yaml").read_text())
        env_names = [e["name"] for e in svc["spec"]["template"]["spec"]["containers"][0]["env"]]
        assert "API_KEY" in env_names

    def test_custom_service_name_used_in_image(self, tmp_path):
        from agentdeploy.targets.cloud_run import CloudRunTarget

        app = self._make_app()
        result = (
            CloudRunTarget(app, project="proj", service_name="my-custom-svc")
            .with_output_dir(str(tmp_path))
            .build()
        )
        assert "my-custom-svc" in result.image


class TestDockerComposeExtended:
    def _make_app(self):
        from agentdeploy import AgentApp

        return AgentApp("compose-svc").wrap(_make_langgraph())

    def test_with_otel_collector_adds_sidecar(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        app = self._make_app()
        result = (
            deploy(app)
            .to_docker_compose(output_dir=str(tmp_path))
            .with_otel_collector()
            .build()
        )
        compose = yaml.safe_load(Path(result.compose_path).read_text())
        assert "otel-collector" in compose["services"]
        env = compose["services"]["compose-svc"]["environment"]
        assert "OTEL_EXPORTER_OTLP_ENDPOINT" in env
        assert "otel-collector" in compose["services"]["compose-svc"]["depends_on"]

    def test_with_service_adds_custom_sidecar(self, tmp_path):
        import yaml

        from agentdeploy import deploy

        app = self._make_app()
        result = (
            deploy(app)
            .to_docker_compose(output_dir=str(tmp_path))
            .with_service("postgres", {"image": "postgres:15", "environment": {"POSTGRES_DB": "agents"}})
            .build()
        )
        compose = yaml.safe_load(Path(result.compose_path).read_text())
        assert "postgres" in compose["services"]
        assert compose["services"]["postgres"]["image"] == "postgres:15"


class TestAdapterValidationExtended:
    def test_langgraph_validate_rejects_non_compiled_graph(self):
        from agentdeploy.adapters.registry import _LangGraphAdapter

        class FakeGraph:
            pass

        FakeGraph.__name__ = "StateGraph"
        FakeGraph.__module__ = "langgraph.graph"
        obj = object.__new__(FakeGraph)
        with pytest.raises(ValueError, match="compile"):
            _LangGraphAdapter(obj)

    def test_crewai_validate_rejects_wrong_class(self):
        from agentdeploy.adapters.registry import _CrewAIAdapter

        class FakeCrew:
            pass

        FakeCrew.__name__ = "NotACrew"
        FakeCrew.__module__ = "some.other.module"
        obj = object.__new__(FakeCrew)
        with pytest.raises(ValueError, match="CrewAI"):
            _CrewAIAdapter(obj)

    def test_openai_agent_validate_rejects_wrong_module(self):
        from agentdeploy.adapters.registry import _OpenAIAgentAdapter

        class Agent:
            pass

        Agent.__module__ = "langchain.agents"
        obj = object.__new__(Agent)
        with pytest.raises(ValueError, match="OpenAI Agents SDK"):
            _OpenAIAgentAdapter(obj)

    def test_openai_agent_validate_rejects_wrong_class_name(self):
        from agentdeploy.adapters.registry import _OpenAIAgentAdapter

        class Runner:
            pass

        Runner.__module__ = "agents"
        obj = object.__new__(Runner)
        with pytest.raises(ValueError, match="Agent class"):
            _OpenAIAgentAdapter(obj)

    def test_openai_adapter_pip_extras(self):
        from agentdeploy.adapters.registry import _OpenAIAgentAdapter

        class Agent:
            pass

        Agent.__module__ = "agents"
        obj = object.__new__(Agent)
        adapter = object.__new__(_OpenAIAgentAdapter)
        adapter.agent = obj
        extras = adapter.pip_extras()
        assert any("openai" in e for e in extras)

    def test_openai_adapter_entrypoint_code(self):
        from agentdeploy.adapters.registry import _OpenAIAgentAdapter

        class Agent:
            pass

        Agent.__module__ = "agents"
        obj = object.__new__(Agent)
        adapter = object.__new__(_OpenAIAgentAdapter)
        adapter.agent = obj
        code = adapter.entrypoint_code("my-agent", 8080)
        assert "Runner" in code
        assert "8080" in code

    def test_callable_validate_rejects_non_callable(self):
        from agentdeploy.adapters.registry import _CallableAdapter

        adapter = object.__new__(_CallableAdapter)
        adapter.agent = 42
        with pytest.raises(ValueError, match="callable"):
            adapter.validate()

    def test_callable_pip_extras_is_empty(self):
        from agentdeploy.adapters.registry import _CallableAdapter

        async def my_agent(x):
            return x

        adapter = object.__new__(_CallableAdapter)
        adapter.agent = my_agent
        assert adapter.pip_extras() == []

    def test_callable_entrypoint_code(self):
        from agentdeploy.adapters.registry import _CallableAdapter

        async def my_agent(x):
            return x

        adapter = object.__new__(_CallableAdapter)
        adapter.agent = my_agent
        code = adapter.entrypoint_code("my-svc", 9000)
        assert "9000" in code
        assert "my-svc" in code

    def test_detect_raises_for_undetectable_agent(self):
        from agentdeploy.adapters.registry import AdapterRegistry

        class WeirdThing:
            pass

        WeirdThing.__module__ = "some.proprietary.sdk"
        obj = object.__new__(WeirdThing)
        with pytest.raises(ValueError, match="Could not detect framework"):
            AdapterRegistry.detect(obj)

    def test_register_custom_adapter(self):
        from agentdeploy.adapters.base import AgentAdapter
        from agentdeploy.adapters.registry import AdapterRegistry

        class MyCustomAdapter(AgentAdapter):
            framework_name = "custom"

            def validate(self) -> None:
                pass

            def pip_extras(self) -> list[str]:
                return ["my-lib"]

            def entrypoint_code(self, app_name: str, port: int) -> str:
                return f"# {app_name}"

        AdapterRegistry.register("custom", MyCustomAdapter)
        assert any(k == "custom" for k, _ in AdapterRegistry._registry)

    def test_adapter_base_repr(self):
        from agentdeploy.adapters.registry import _CallableAdapter

        async def my_agent(x):
            return x

        adapter = object.__new__(_CallableAdapter)
        adapter.agent = my_agent
        r = repr(adapter)
        assert "callable" in r


class TestAgentAppExtended:
    def test_port_override(self):
        from agentdeploy import AgentApp

        app = AgentApp("svc").wrap(_make_langgraph()).port(9000)
        assert app._port == 9000

    def test_health_path_override(self):
        from agentdeploy import AgentApp

        app = AgentApp("svc").wrap(_make_langgraph()).health_path("/ping")
        assert app._health_path == "/ping"


class TestBudgetGuardExtended:
    def test_reset_clears_spend_and_alert(self, monkeypatch):
        from agentdeploy import BudgetGuard

        calls = []
        monkeypatch.setattr("httpx.post", lambda url, **kw: calls.append(url))
        guard = BudgetGuard(
            limit_usd=10.00,
            alert_at_pct=80,
            alert_webhook="https://example.com/alert",
        )
        guard.record(9.00)  # fires alert
        assert len(calls) == 1
        assert guard.spent_usd == 9.00

        guard.reset()
        assert guard.spent_usd == 0.0
        assert not guard._alert_fired

        guard.record(9.00)  # alert fires again after reset
        assert len(calls) == 2


class TestKubernetesTargetExtended:
    def _make_app(self, name: str = "k8s-agent"):
        from agentdeploy import AgentApp

        return AgentApp(name).wrap(_make_langgraph()).resources(memory_mb=1024)

    def test_with_hitl_gate_sets_config(self, tmp_path):
        from agentdeploy import deploy
        from agentdeploy.core.hitl import HITLConfig

        app = self._make_app()
        target = (
            deploy(app)
            .to_kubernetes()
            .with_hitl_gate(webhook="https://example.com/approve", timeout_seconds=1800)
        )
        assert isinstance(target._hitl, HITLConfig)
        assert target._hitl.webhook == "https://example.com/approve"
        assert target._hitl.timeout_seconds == 1800

    def test_with_telemetry_sets_otel_config(self, tmp_path):
        from agentdeploy import deploy
        from agentdeploy.core.observability import OtelConfig

        app = self._make_app()
        target = (
            deploy(app)
            .to_kubernetes()
            .with_telemetry(endpoint="http://otel:4317", service_name="my-svc")
        )
        assert isinstance(target._otel, OtelConfig)
        assert target._otel.endpoint == "http://otel:4317"
        assert target._otel.service_name == "my-svc"

    def test_with_base_image_overrides_default(self, tmp_path):
        from agentdeploy import deploy

        app = self._make_app()
        result = (
            deploy(app)
            .to_kubernetes()
            .with_base_image("python:3.12-alpine")
            .with_output_dir(str(tmp_path))
            .build()
        )
        dockerfile = (tmp_path / "k8s-agent" / "Dockerfile").read_text()
        assert "python:3.12-alpine" in dockerfile

    def test_build_result_repr(self, tmp_path):
        from agentdeploy import deploy

        app = self._make_app()
        result = deploy(app).to_kubernetes().with_output_dir(str(tmp_path)).build()
        r = repr(result)
        assert "k8s-agent" in r
        assert "kubernetes" in r

    def test_canary_with_secrets_inserts_secret_note(self, tmp_path):
        from agentdeploy import AgentApp, deploy

        app = (
            AgentApp("secret-agent")
            .wrap(_make_langgraph())
            .env("API_KEY", from_secret="api-key-secret")
        )
        result = (
            deploy(app)
            .to_kubernetes(image="secret-agent:0.2.0")
            .with_replicas(10)
            .with_canary(percent=10, stable_image="secret-agent:0.1.0")
            .with_output_dir(str(tmp_path))
            .build()
        )
        steps_text = " ".join(result.next_steps)
        assert "secret.yaml" in steps_text

    def test_with_telemetry_uses_app_name_as_default_service_name(self):
        from agentdeploy import deploy

        app = self._make_app("my-k8s-agent")
        target = deploy(app).to_kubernetes().with_telemetry(endpoint="http://otel:4317")
        assert target._otel.service_name == "my-k8s-agent"


class TestHITLGateExtended:
    @pytest.mark.asyncio
    async def test_console_modify_returns_modified_state(self, monkeypatch):
        from agentdeploy import HITLDecision, HITLGate

        responses = iter(["modify", '{"key": "modified"}'])
        monkeypatch.setattr("builtins.input", lambda _: next(responses))
        gate = HITLGate(console_fallback=True)
        result = await gate.checkpoint({"key": "original"}, description="test")
        assert result.decision == HITLDecision.MODIFY
        assert result.modified_state == {"key": "modified"}
        assert result.reviewer == "console"

    @pytest.mark.asyncio
    async def test_webhook_delivery_and_resolve(self, monkeypatch):
        import asyncio

        from agentdeploy import CheckpointResult, HITLDecision, HITLGate

        posted = []

        class FakeResponse:
            pass

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def post(self, url, json=None, timeout=None):
                posted.append((url, json))
                return FakeResponse()

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)

        gate = HITLGate(webhook="https://example.com/approve", timeout_seconds=5)

        approve_result = CheckpointResult(decision=HITLDecision.APPROVE, reviewer="tester")

        async def resolve_after_delay():
            await asyncio.sleep(0.05)
            checkpoint_id = list(gate._pending.keys())[0]
            await gate.resolve(checkpoint_id, approve_result)

        task = asyncio.create_task(resolve_after_delay())
        result = await gate.checkpoint("some-state", description="pay invoice")
        await task

        assert result.decision == HITLDecision.APPROVE
        assert result.reviewer == "tester"
        assert len(posted) == 1
        assert posted[0][0] == "https://example.com/approve"

    @pytest.mark.asyncio
    async def test_webhook_timeout_returns_reject(self, monkeypatch):
        from agentdeploy import HITLDecision, HITLGate

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def post(self, url, json=None, timeout=None):
                pass

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)

        gate = HITLGate(webhook="https://example.com/approve", timeout_seconds=0.01)
        result = await gate.checkpoint("state")
        assert result.decision == HITLDecision.REJECT
        assert "timed out" in result.reason

    @pytest.mark.asyncio
    async def test_webhook_timeout_auto_approve(self, monkeypatch):
        from agentdeploy import HITLDecision, HITLGate

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def post(self, url, json=None, timeout=None):
                pass

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)

        gate = HITLGate(
            webhook="https://example.com/approve",
            timeout_seconds=1,
            auto_approve_after=1,
        )
        result = await gate.checkpoint("state")
        assert result.decision == HITLDecision.APPROVE
        assert "auto-approved" in result.reason

    @pytest.mark.asyncio
    async def test_resolve_ignores_unknown_checkpoint(self):
        from agentdeploy import CheckpointResult, HITLDecision, HITLGate

        gate = HITLGate()
        result = CheckpointResult(decision=HITLDecision.APPROVE)
        await gate.resolve("nonexistent-id", result)

    @pytest.mark.asyncio
    async def test_slack_webhook_timeout_returns_reject(self, monkeypatch):
        from agentdeploy import HITLDecision, HITLGate

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def post(self, url, json=None, timeout=None):
                pass

        monkeypatch.setattr("httpx.AsyncClient", FakeClient)

        gate = HITLGate(slack_webhook="https://hooks.slack.com/xxx", timeout_seconds=0.01)
        result = await gate.checkpoint("state", description="review this")
        assert result.decision == HITLDecision.REJECT
        assert "Slack" in result.reason

    @pytest.mark.asyncio
    async def test_webhook_delivery_failure_still_waits(self, monkeypatch):
        import asyncio

        from agentdeploy import CheckpointResult, HITLDecision, HITLGate

        class FailingClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def post(self, url, json=None, timeout=None):
                raise ConnectionError("network down")

        monkeypatch.setattr("httpx.AsyncClient", FailingClient)

        gate = HITLGate(webhook="https://example.com/approve", timeout_seconds=5)

        async def resolve_after_delay():
            await asyncio.sleep(0.05)
            if gate._pending:
                checkpoint_id = list(gate._pending.keys())[0]
                await gate.resolve(
                    checkpoint_id, CheckpointResult(decision=HITLDecision.APPROVE)
                )

        task = asyncio.create_task(resolve_after_delay())
        result = await gate.checkpoint("state")
        await task
        assert result.decision == HITLDecision.APPROVE


class TestCLI:
    def test_version_command(self):
        from typer.testing import CliRunner

        from agentdeploy import __version__
        from agentdeploy.cli.main import app

        runner = CliRunner()
        result = runner.invoke(app, ["version"])
        assert result.exit_code == 0
        assert __version__ in result.output

    def test_init_creates_project_dir(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        result = runner.invoke(app, ["init", "my-agent", "--framework", "langgraph"])
        assert result.exit_code == 0
        assert (tmp_path / "my-agent").is_dir()
        assert (tmp_path / "my-agent" / "agent.py").exists()
        assert (tmp_path / "my-agent" / "agentdeploy_config.py").exists()

    def test_init_fails_if_dir_exists(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        (tmp_path / "existing").mkdir()
        runner = CliRunner()
        result = runner.invoke(app, ["init", "existing"])
        assert result.exit_code == 1

    def test_init_crewai_framework(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        result = runner.invoke(app, ["init", "crew-proj", "--framework", "crewai"])
        assert result.exit_code == 0
        agent_py = (tmp_path / "crew-proj" / "agent.py").read_text()
        assert "Crew" in agent_py

    def test_validate_missing_config_file(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        result = runner.invoke(app, ["validate", "--config", "nonexistent.py"])
        assert result.exit_code == 1
        assert "not found" in result.output

    def test_validate_valid_config(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        config_py = tmp_path / "agentdeploy_config.py"
        config_py.write_text(
            "from agentdeploy import AgentApp\n"
            "async def agent(x): return x\n"
            "app = AgentApp('test-agent').wrap(agent)\n"
        )
        runner = CliRunner()
        result = runner.invoke(app, ["validate", "--config", str(config_py)])
        assert result.exit_code == 0
        assert "Validation passed" in result.output

    def test_validate_config_with_error(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        config_py = tmp_path / "agentdeploy_config.py"
        config_py.write_text("raise RuntimeError('bad config')\n")
        runner = CliRunner()
        result = runner.invoke(app, ["validate", "--config", str(config_py)])
        assert result.exit_code == 1

    def test_validate_config_missing_app_variable(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        config_py = tmp_path / "agentdeploy_config.py"
        config_py.write_text("x = 42\n")
        runner = CliRunner()
        result = runner.invoke(app, ["validate", "--config", str(config_py)])
        assert result.exit_code == 1

    def test_build_missing_config_file(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        result = runner.invoke(app, ["build", "--config", "missing.py"])
        assert result.exit_code == 1
        assert "not found" in result.output

    def test_build_dry_run(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        config_py = tmp_path / "agentdeploy_config.py"
        config_py.write_text(
            "from agentdeploy import AgentApp\n"
            "async def agent(x): return x\n"
            "app = AgentApp('dry-agent').wrap(agent)\n"
        )
        runner = CliRunner()
        result = runner.invoke(
            app, ["build", "--config", str(config_py), "--dry-run"]
        )
        assert result.exit_code == 0
        assert "Dry run" in result.output

    def test_build_success(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        config_py = tmp_path / "agentdeploy_config.py"
        config_py.write_text(
            "from agentdeploy import AgentApp\n"
            "async def agent(x): return x\n"
            "app = AgentApp('build-agent').wrap(agent)\n"
        )
        runner = CliRunner()
        result = runner.invoke(
            app,
            ["build", "--config", str(config_py), "--output", str(tmp_path / "out")],
        )
        assert result.exit_code == 0
        assert "Build complete" in result.output

    def test_build_config_load_error(self, tmp_path, monkeypatch):
        from typer.testing import CliRunner

        from agentdeploy.cli.main import app

        monkeypatch.chdir(tmp_path)
        config_py = tmp_path / "agentdeploy_config.py"
        config_py.write_text("raise ImportError('missing dep')\n")
        runner = CliRunner()
        result = runner.invoke(
            app, ["build", "--config", str(config_py)]
        )
        assert result.exit_code == 1
