"""Shared fixtures for real (no-mock) tests, matching the rest of this
portfolio's testing philosophy. Every fixture here isolates test data away
from the real ~/.cadence/cadence.db -- tests must never read or write the
user's actual health data."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from cadence import store

_SYNTHETIC_EXPORT_XML = """<?xml version="1.0" encoding="UTF-8"?>
<HealthData locale="en_US">
<ExportDate value="2026-07-10 08:00:00 -0400"/>
<Me HKCharacteristicTypeIdentifierDateOfBirth="1999-01-01" HKCharacteristicTypeIdentifierBiologicalSex="HKBiologicalSexMale"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-09 23:00:00 -0400" endDate="2026-07-10 06:55:00 -0400" value="HKCategoryValueSleepAnalysisInBed"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-09 23:05:00 -0400" endDate="2026-07-10 00:30:00 -0400" value="HKCategoryValueSleepAnalysisAsleepCore"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-10 00:30:00 -0400" endDate="2026-07-10 01:45:00 -0400" value="HKCategoryValueSleepAnalysisAsleepDeep"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-10 01:45:00 -0400" endDate="2026-07-10 02:20:00 -0400" value="HKCategoryValueSleepAnalysisAwake"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-10 02:20:00 -0400" endDate="2026-07-10 04:30:00 -0400" value="HKCategoryValueSleepAnalysisAsleepCore"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-10 04:30:00 -0400" endDate="2026-07-10 06:50:00 -0400" value="HKCategoryValueSleepAnalysisAsleepREM"/>
<Record type="HKCategoryTypeIdentifierSleepAnalysis" sourceName="Watch" unit="" startDate="2026-07-11 23:00:00 -0400" endDate="2026-07-12 06:00:00 -0400" value="HKCategoryValueSleepAnalysisAsleepCore"/>
<Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count" startDate="2026-07-09 08:00:00 -0400" endDate="2026-07-09 08:05:00 -0400" value="120"/>
<Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count" startDate="2026-07-09 12:00:00 -0400" endDate="2026-07-09 12:05:00 -0400" value="450"/>
<Record type="HKQuantityTypeIdentifierStepCount" sourceName="iPhone" unit="count" startDate="2026-07-09 18:00:00 -0400" endDate="2026-07-09 18:05:00 -0400" value="900"/>
<Record type="HKQuantityTypeIdentifierActiveEnergyBurned" sourceName="Watch" unit="kcal" startDate="2026-07-09 08:00:00 -0400" endDate="2026-07-09 08:05:00 -0400" value="12.5"/>
<Record type="HKQuantityTypeIdentifierActiveEnergyBurned" sourceName="Watch" unit="kcal" startDate="2026-07-09 18:00:00 -0400" endDate="2026-07-09 18:05:00 -0400" value="80.2"/>
<Record type="HKQuantityTypeIdentifierRestingHeartRate" sourceName="Watch" unit="count/min" startDate="2026-07-09 09:00:00 -0400" endDate="2026-07-09 09:00:00 -0400" value="54"/>
<Record type="HKQuantityTypeIdentifierHeartRateVariabilitySDNN" sourceName="Watch" unit="ms" startDate="2026-07-09 09:00:00 -0400" endDate="2026-07-09 09:00:00 -0400" value="42.1"/>
<Record type="HKQuantityTypeIdentifierDistanceWalkingRunning" sourceName="iPhone" unit="mi" startDate="2026-07-09 18:00:00 -0400" endDate="2026-07-09 18:30:00 -0400" value="2.5"/>
<Record type="HKQuantityTypeIdentifierEnvironmentalAudioExposure" sourceName="Watch" unit="dBASPL" startDate="2026-07-09 12:00:00 -0400" endDate="2026-07-09 12:05:00 -0400" value="65"/>
<Workout workoutActivityType="HKWorkoutActivityTypeRunning" duration="32" durationUnit="min" totalDistance="2.5" totalDistanceUnit="mi" totalEnergyBurned="310" totalEnergyBurnedUnit="kcal" sourceName="Watch" startDate="2026-07-09 18:00:00 -0400" endDate="2026-07-09 18:32:00 -0400">
<MetadataEntry key="HKIndoorWorkout" value="0"/>
<WorkoutEvent type="HKWorkoutEventTypePause" date="2026-07-09 18:15:00 -0400"/>
</Workout>
</HealthData>
"""


@pytest.fixture
def isolated_db(tmp_path: Path):
    """A real SQLite store at a throwaway path -- never touches the real
    ~/.cadence/cadence.db."""
    conn = store.connect(tmp_path / "test-cadence.db")
    yield conn
    conn.close()


@pytest.fixture
def synthetic_export_zip(tmp_path: Path) -> Path:
    """A real (small, synthetic, non-personal) Apple Health export.zip,
    matching the real export's directory structure
    (apple_health_export/export.xml inside the zip)."""
    xml_path = tmp_path / "export.xml"
    xml_path.write_text(_SYNTHETIC_EXPORT_XML)
    zip_path = tmp_path / "export.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.write(xml_path, arcname="apple_health_export/export.xml")
    return zip_path


@pytest.fixture
def synthetic_export_xml(tmp_path: Path) -> Path:
    """A bare export.xml (no zip wrapper) -- exercises the non-.zip import
    path."""
    xml_path = tmp_path / "export.xml"
    xml_path.write_text(_SYNTHETIC_EXPORT_XML)
    return xml_path
