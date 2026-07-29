"""
KubernetesTarget — generates production-ready Kubernetes manifests
and a Dockerfile from an AgentApp.

Outputs (standard):
  ./deploy/<name>/Dockerfile
  ./deploy/<name>/k8s/deployment.yaml
  ./deploy/<name>/k8s/service.yaml
  ./deploy/<name>/k8s/hpa.yaml
  ./deploy/<name>/k8s/secret.yaml  (if secrets declared)
  ./deploy/<name>/k8s/kustomization.yaml

Outputs (canary, native strategy):
  ./deploy/<name>/k8s/deployment-stable.yaml
  ./deploy/<name>/k8s/deployment-canary.yaml
  (+ service, hpa, kustomization as above)

Outputs (canary, istio strategy):
  (+ destination-rule.yaml, virtual-service.yaml)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from agentdeploy.adapters.base import AgentAdapter
from agentdeploy.core.app import AgentApp, AgentConfig
from agentdeploy.core.hitl import HITLConfig
from agentdeploy.core.observability import OtelConfig


@dataclass
class CanaryConfig:
    stable_image: str
    percent: int
    strategy: str = "native"


@dataclass
class KubernetesTarget:
    app: AgentApp
    namespace: str = "default"
    image: str = ""
    registry: str = ""

    _replicas: int = field(default=1, init=False)
    _autoscale_min: int = field(default=1, init=False)
    _autoscale_max: int = field(default=5, init=False)
    _autoscale_cpu_pct: int = field(default=70, init=False)
    _hitl: HITLConfig | None = field(default=None, init=False)
    _otel: OtelConfig | None = field(default=None, init=False)
    _output_dir: str = field(default="./deploy", init=False)
    _python_version: str = field(default="3.11", init=False)
    _base_image: str = field(default="python:3.11-slim", init=False)
    _canary: CanaryConfig | None = field(default=None, init=False)

    def with_replicas(self, count: int) -> KubernetesTarget:
        self._replicas = count
        return self

    def with_autoscale(
        self,
        *,
        min: int = 1,
        max: int = 10,
        cpu_percent: int = 70,
    ) -> KubernetesTarget:
        self._autoscale_min = min
        self._autoscale_max = max
        self._autoscale_cpu_pct = cpu_percent
        return self

    def with_hitl_gate(
        self,
        *,
        webhook: str = "",
        slack_channel: str = "",
        timeout_seconds: int = 3600,
    ) -> KubernetesTarget:
        self._hitl = HITLConfig(
            webhook=webhook,
            slack_channel=slack_channel,
            timeout_seconds=timeout_seconds,
        )
        return self

    def with_telemetry(
        self,
        *,
        endpoint: str = "http://otel-collector:4317",
        service_name: str = "",
    ) -> KubernetesTarget:
        self._otel = OtelConfig(
            endpoint=endpoint,
            service_name=service_name or self.app.name,
        )
        return self

    def with_output_dir(self, path: str) -> KubernetesTarget:
        self._output_dir = path
        return self

    def with_base_image(self, image: str) -> KubernetesTarget:
        self._base_image = image
        return self

    def with_canary(
        self,
        *,
        percent: int,
        stable_image: str,
        strategy: str = "native",
    ) -> KubernetesTarget:
        """Enable canary rollout for this deployment.

        Args:
            percent: Percentage of traffic (or replica share) to route to the
                canary. Must be between 1 and 99 exclusive.
            stable_image: The currently-running image that will serve stable
                traffic. The new image (self.image) becomes the canary.
            strategy: "native" (replica-ratio split, no service mesh) or
                "istio" (exact weight split via VirtualService).
        """
        if not stable_image:
            raise ValueError(
                "stable_image is required — it is the currently-running image "
                "that will continue to serve stable traffic."
            )
        if not isinstance(percent, (int, float)) or not (0 < int(percent) < 100):
            raise ValueError(f"percent must be between 1 and 99 (exclusive), got {percent!r}.")
        if strategy not in ("native", "istio"):
            raise ValueError(f"strategy must be 'native' or 'istio', got {strategy!r}.")
        self._canary = CanaryConfig(
            stable_image=stable_image,
            percent=int(percent),
            strategy=strategy,
        )
        return self

    def build(self) -> BuildResult:
        """Generate all deployment artifacts and write them to disk."""
        cfg = self.app.to_config()
        adapter = self.app._adapter
        assert adapter is not None, "AgentApp has no wrapped agent — call .wrap() first"
        out = Path(self._output_dir) / cfg.name
        k8s_dir = out / "k8s"
        out.mkdir(parents=True, exist_ok=True)
        k8s_dir.mkdir(parents=True, exist_ok=True)

        files: list[Path] = []
        k8s_resources: list[str] = []

        df_path = out / "Dockerfile"
        df_path.write_text(self._generate_dockerfile(cfg, adapter))
        files.append(df_path)

        server_path = out / "server.py"
        server_path.write_text(adapter.entrypoint_code(cfg.name, self.app._port))
        files.append(server_path)

        if self._canary:
            canary_replicas = max(1, round(self._replicas * self._canary.percent / 100))
            stable_replicas = max(1, self._replicas - canary_replicas)

            stable_path = k8s_dir / "deployment-stable.yaml"
            stable_path.write_text(
                yaml.dump(
                    self._build_deployment_dict(
                        cfg,
                        name=cfg.name,
                        image=self._canary.stable_image,
                        replicas=stable_replicas,
                        track="stable",
                    ),
                    default_flow_style=False,
                )
            )
            files.append(stable_path)
            k8s_resources.append("deployment-stable.yaml")

            canary_path = k8s_dir / "deployment-canary.yaml"
            canary_path.write_text(
                yaml.dump(
                    self._build_deployment_dict(
                        cfg,
                        name=f"{cfg.name}-canary",
                        image=self.image,
                        replicas=canary_replicas,
                        track="canary",
                    ),
                    default_flow_style=False,
                )
            )
            files.append(canary_path)
            k8s_resources.append("deployment-canary.yaml")

            if self._canary.strategy == "istio":
                dr_path = k8s_dir / "destination-rule.yaml"
                dr_path.write_text(
                    yaml.dump(self._istio_destination_rule(cfg), default_flow_style=False)
                )
                files.append(dr_path)

                vs_path = k8s_dir / "virtual-service.yaml"
                vs_path.write_text(
                    yaml.dump(self._istio_virtual_service(cfg), default_flow_style=False)
                )
                files.append(vs_path)
        else:
            dep_path = k8s_dir / "deployment.yaml"
            dep_path.write_text(yaml.dump(self._deployment_manifest(cfg), default_flow_style=False))
            files.append(dep_path)
            k8s_resources.append("deployment.yaml")

        svc_path = k8s_dir / "service.yaml"
        svc_path.write_text(yaml.dump(self._service_manifest(cfg), default_flow_style=False))
        files.append(svc_path)
        k8s_resources.append("service.yaml")

        hpa_path = k8s_dir / "hpa.yaml"
        hpa_path.write_text(yaml.dump(self._hpa_manifest(cfg), default_flow_style=False))
        files.append(hpa_path)
        k8s_resources.append("hpa.yaml")

        if cfg.secrets:
            sec_path = k8s_dir / "secret.yaml"
            sec_path.write_text(yaml.dump(self._secret_placeholder(cfg), default_flow_style=False))
            files.append(sec_path)
            k8s_resources.append("secret.yaml")

        if self._canary and self._canary.strategy == "istio":
            k8s_resources.extend(["destination-rule.yaml", "virtual-service.yaml"])

        kust_path = k8s_dir / "kustomization.yaml"
        kust_path.write_text(
            yaml.dump(self._kustomization(k8s_resources), default_flow_style=False)
        )
        files.append(kust_path)

        return BuildResult(
            app_name=cfg.name,
            target="kubernetes",
            output_dir=str(out),
            files=[str(f) for f in files],
            image=self.image,
            namespace=self.namespace,
            next_steps=self._next_steps(cfg),
        )

    def _generate_dockerfile(self, cfg: AgentConfig, adapter: AgentAdapter) -> str:
        extras = adapter.pip_extras()
        pip_install = " ".join(extras) if extras else ""
        env_lines = "\n".join(f'ENV {k}="{v}"' for k, v in cfg.env_vars.items())
        # Healthcheck uses stdlib urllib so we don't need curl — keeps the
        # image slim and avoids an apt-get layer + cache invalidation.
        probe_url = f"http://localhost:{self.app._port}{self.app._health_path}"
        healthcheck_probe = (
            'python -c "import urllib.request,sys; '
            f"sys.exit(0 if urllib.request.urlopen('{probe_url}',timeout=5)"
            '.status==200 else 1)"'
        )
        return f"""FROM {self._base_image}

WORKDIR /app

COPY requirements.txt* ./
RUN pip install --no-cache-dir fastapi uvicorn{(" " + pip_install) if pip_install else ""} \\
    $(test -f requirements.txt && echo "-r requirements.txt" || echo "")

COPY . .

{env_lines}

EXPOSE {self.app._port}

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \\
    CMD {healthcheck_probe} || exit 1

CMD ["python", "server.py"]
"""

    def _build_deployment_dict(
        self,
        cfg: AgentConfig,
        *,
        name: str,
        image: str,
        replicas: int,
        track: str | None = None,
    ) -> dict[str, Any]:
        """Core deployment manifest builder shared by standard and canary paths."""
        full_image = f"{self.registry}/{image}" if self.registry else image
        env_vars: list[dict[str, Any]] = [{"name": k, "value": v} for k, v in cfg.env_vars.items()]
        for secret_name in cfg.secrets:
            env_vars.append(
                {
                    "name": secret_name.upper().replace("-", "_"),
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": f"{cfg.name}-secrets",
                            "key": secret_name,
                        }
                    },
                }
            )

        pod_labels: dict[str, str] = {"app": cfg.name, "version": cfg.version}
        selector_labels: dict[str, str] = {"app": cfg.name}
        if track:
            pod_labels["track"] = track
            selector_labels["track"] = track

        return {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "name": name,
                "namespace": self.namespace,
                "labels": {"app": cfg.name, "version": cfg.version},
            },
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": selector_labels},
                "template": {
                    "metadata": {"labels": pod_labels},
                    "spec": {
                        "containers": [
                            {
                                "name": cfg.name,
                                "image": full_image,
                                "imagePullPolicy": "Always",
                                "ports": [{"containerPort": self.app._port}],
                                "env": env_vars,
                                "resources": {
                                    "requests": {
                                        "memory": f"{cfg.memory_mb // 2}Mi",
                                        "cpu": "250m",
                                    },
                                    "limits": {
                                        "memory": f"{cfg.memory_mb}Mi",
                                        "cpu": "1000m",
                                    },
                                },
                                "livenessProbe": {
                                    "httpGet": {
                                        "path": self.app._health_path,
                                        "port": self.app._port,
                                    },
                                    "initialDelaySeconds": 15,
                                    "periodSeconds": 30,
                                },
                                "readinessProbe": {
                                    "httpGet": {
                                        "path": self.app._health_path,
                                        "port": self.app._port,
                                    },
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                },
                            }
                        ],
                        "terminationGracePeriodSeconds": cfg.timeout_seconds,
                    },
                },
            },
        }

    def _deployment_manifest(self, cfg: AgentConfig) -> dict[str, Any]:
        return self._build_deployment_dict(
            cfg, name=cfg.name, image=self.image, replicas=self._replicas
        )

    def _service_manifest(self, cfg: AgentConfig) -> dict[str, Any]:
        return {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": cfg.name, "namespace": self.namespace},
            "spec": {
                "selector": {"app": cfg.name},
                "ports": [{"port": 80, "targetPort": self.app._port, "protocol": "TCP"}],
                "type": "ClusterIP",
            },
        }

    def _hpa_manifest(self, cfg: AgentConfig) -> dict[str, Any]:
        return {
            "apiVersion": "autoscaling/v2",
            "kind": "HorizontalPodAutoscaler",
            "metadata": {"name": f"{cfg.name}-hpa", "namespace": self.namespace},
            "spec": {
                "scaleTargetRef": {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "name": cfg.name,
                },
                "minReplicas": self._autoscale_min,
                "maxReplicas": self._autoscale_max,
                "metrics": [
                    {
                        "type": "Resource",
                        "resource": {
                            "name": "cpu",
                            "target": {
                                "type": "Utilization",
                                "averageUtilization": self._autoscale_cpu_pct,
                            },
                        },
                    }
                ],
            },
        }

    def _secret_placeholder(self, cfg: AgentConfig) -> dict[str, Any]:
        return {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": f"{cfg.name}-secrets",
                "namespace": self.namespace,
            },
            "type": "Opaque",
            "stringData": {s: f"<FILL_IN_{s.upper()}>" for s in cfg.secrets},
        }

    def _kustomization(self, resources: list[str]) -> dict[str, Any]:
        return {
            "apiVersion": "kustomize.config.k8s.io/v1beta1",
            "kind": "Kustomization",
            "resources": resources,
        }

    def _istio_destination_rule(self, cfg: AgentConfig) -> dict[str, Any]:
        return {
            "apiVersion": "networking.istio.io/v1alpha1",
            "kind": "DestinationRule",
            "metadata": {"name": cfg.name, "namespace": self.namespace},
            "spec": {
                "host": cfg.name,
                "subsets": [
                    {"name": "stable", "labels": {"track": "stable"}},
                    {"name": "canary", "labels": {"track": "canary"}},
                ],
            },
        }

    def _istio_virtual_service(self, cfg: AgentConfig) -> dict[str, Any]:
        assert self._canary is not None
        stable_weight = 100 - self._canary.percent
        canary_weight = self._canary.percent
        return {
            "apiVersion": "networking.istio.io/v1alpha1",
            "kind": "VirtualService",
            "metadata": {"name": cfg.name, "namespace": self.namespace},
            "spec": {
                "hosts": [cfg.name],
                "http": [
                    {
                        "route": [
                            {
                                "destination": {"host": cfg.name, "subset": "stable"},
                                "weight": stable_weight,
                            },
                            {
                                "destination": {"host": cfg.name, "subset": "canary"},
                                "weight": canary_weight,
                            },
                        ]
                    }
                ],
            },
        }

    def _next_steps(self, cfg: AgentConfig) -> list[str]:
        full_image = f"{self.registry}/{self.image}" if self.registry else self.image

        if self._canary:
            steps = [
                f"1. docker build -t {full_image} ./deploy/{cfg.name}",
                f"2. docker push {full_image}",
                f"3. kubectl apply -k ./deploy/{cfg.name}/k8s/",
                f"4. kubectl rollout status deployment/{cfg.name} -n {self.namespace}",
                f"5. kubectl rollout status deployment/{cfg.name}-canary -n {self.namespace}",
                f"6. # Monitor: kubectl get pods -l app={cfg.name},track=canary -n {self.namespace}",
            ]
            if self._canary.strategy == "istio":
                steps += [
                    f"7. # Promote: set canary weight to 100 in virtual-service.yaml → kubectl apply -k ./deploy/{cfg.name}/k8s/",
                    f"8. # Rollback: set canary weight to 0 in virtual-service.yaml → kubectl apply -k ./deploy/{cfg.name}/k8s/",
                ]
            else:
                steps += [
                    f"7. # Promote: kubectl scale deployment/{cfg.name}-canary --replicas={self._replicas} -n {self.namespace} && kubectl delete deployment/{cfg.name} -n {self.namespace}",
                    f"8. # Rollback: kubectl delete deployment/{cfg.name}-canary -n {self.namespace}",
                ]
            if cfg.secrets:
                steps.insert(2, f"   (fill in ./deploy/{cfg.name}/k8s/secret.yaml before applying)")
            return steps

        steps = [
            f"1. docker build -t {full_image} ./deploy/{cfg.name}",
            f"2. docker push {full_image}",
            f"3. kubectl apply -k ./deploy/{cfg.name}/k8s/",
            f"4. kubectl rollout status deployment/{cfg.name} -n {self.namespace}",
        ]
        if cfg.secrets:
            steps.insert(2, f"   (fill in ./deploy/{cfg.name}/k8s/secret.yaml before applying)")
        return steps


@dataclass
class BuildResult:
    app_name: str
    target: str
    output_dir: str
    files: list[str]
    image: str
    namespace: str
    next_steps: list[str]

    def __repr__(self) -> str:
        files_str = "\n  ".join(self.files)
        steps_str = "\n  ".join(self.next_steps)
        return (
            f"\nBuildResult for '{self.app_name}' -> {self.target}\n"
            f"Output: {self.output_dir}\n"
            f"Files:\n  {files_str}\n"
            f"Next steps:\n  {steps_str}\n"
        )
