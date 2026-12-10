"""AutoParts.com deterministic supplier onboarding pipeline."""

__version__ = "0.1.0"

PIPELINE_STAGES = (
    "intake",
    "map",
    "gate1",
    "normalise",
    "gate2",
    "publish_hold",
)

__all__ = ["__version__", "PIPELINE_STAGES"]
