"""The sources gridded runs are read from, by `source.kind` in the config."""

from upslope.archive.sources.base import ArchiveSource


def build_sources() -> dict[str, ArchiveSource]:
    """Every kind of gridded source, by `source.kind`."""
    from upslope.archive.sources.dynamical import DynamicalRunSource
    from upslope.archive.sources.openmeteo import OpenMeteoRunSource

    return {"dynamical": DynamicalRunSource(), "openmeteo": OpenMeteoRunSource()}
