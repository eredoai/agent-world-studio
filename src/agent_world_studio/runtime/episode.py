"""Trusted scoring context for one solver attempt."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from ..artifacts import runtime_revision
from ..bundle_manifest import BundleManifest
from ..scenarios import ScenarioArtifacts, VerificationResult
from ..verification.scoring import verify
from .bundle import EvaluationBundle
from .session import WorldSession, WorldState


@dataclass
class StudioEpisode:
    manifest: BundleManifest
    scenario: ScenarioArtifacts
    session: WorldSession
    initial: WorldState

    def reset(self) -> None:
        self.session.reset()
        self.initial = self.session.state()

    def grade(self) -> VerificationResult:
        return verify(
            scenario=self.scenario, initial=self.initial, final=self.session.state()
        )

    def diagnostics(self, result: VerificationResult) -> dict:
        return {
            "scenario_id": self.scenario.scenario.id,
            "bundle_revision": self.manifest.bundle_revision,
            "provider_versions": self.manifest.provider_versions,
            "runtime_version": self.manifest.runtime_version,
            "runtime_revision": runtime_revision(),
            "assertions": {item.id: item.passed for item in result.assertions},
        }


@contextmanager
def open_episode(bundle: EvaluationBundle, scenario_id: str) -> Iterator[StudioEpisode]:
    scenario = bundle.scenario(scenario_id)
    with bundle.open_session(scenario_id) as session:
        yield StudioEpisode(bundle.manifest, scenario, session, session.state())
