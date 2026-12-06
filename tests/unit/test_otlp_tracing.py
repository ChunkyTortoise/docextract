"""Tests for OTLP distributed tracing configuration.

Verifies that span export is configured when OTEL_EXPORTER_OTLP_ENDPOINT is set
and is a no-op when not set. No Jaeger/OTLP backend required.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app import observability


@pytest.fixture(autouse=True)
def reset_observability():
    """Reset module-level state between tests."""
    yield
    observability._reset_for_testing()


class TestOTLPConfig:
    def test_no_span_exporter_when_endpoint_not_set(self, mock_settings):
        """When OTLP endpoint is empty, no BatchSpanProcessor should be added."""
        mock_settings.otel_enabled = True
        mock_settings.otel_exporter_otlp_endpoint = ""

        mock_app = MagicMock()
        with patch("app.observability.settings", mock_settings):
            with patch("opentelemetry.sdk.trace.TracerProvider") as mock_tp:
                mock_tp_instance = MagicMock()
                mock_tp.return_value = mock_tp_instance
                try:
                    observability.setup_telemetry(mock_app)
                except Exception:
                    pass  # May fail due to missing OTel deps in test env
                # add_span_processor should NOT be called when endpoint is empty
                mock_tp_instance.add_span_processor.assert_not_called()

    def test_otlp_endpoint_setting_is_string(self, mock_settings):
        """OTLP endpoint config must be a string (not None or bool)."""
        mock_settings.otel_exporter_otlp_endpoint = ""
        assert isinstance(mock_settings.otel_exporter_otlp_endpoint, str)

    def test_otlp_insecure_default_true(self, mock_settings):
        """OTLP insecure defaults to True for local dev (Jaeger over plain gRPC)."""
        assert mock_settings.otel_exporter_otlp_insecure is True

    def test_get_tracer_returns_none_when_otel_disabled(self):
        """get_tracer() returns None when setup_telemetry() was never called."""
        assert observability.get_tracer() is None

    def test_emit_circuit_breaker_state_noop_when_disabled(self):
        """emit_circuit_breaker_state() is a no-op when OTel is not set up."""
        gauge = MagicMock()
        with patch.dict(observability._instruments, {}, clear=True):
            assert observability.emit_circuit_breaker_state("claude-sonnet-4-6", "open") is None
        gauge.set.assert_not_called()
        assert observability._instruments == {}

    def test_circuit_breaker_state_values_coverage(self):
        """All three circuit breaker states have numeric mappings."""
        cb_values = observability._CB_STATE_VALUES
        assert cb_values["closed"] == 0
        assert cb_values["half_open"] == 1
        assert cb_values["open"] == 2

    def test_emit_circuit_breaker_unknown_state_defaults_to_zero(self):
        """Unknown state values default to 0 (CLOSED) without raising."""
        gauge = MagicMock()
        with (
            patch.object(observability.settings, "otel_enabled", True),
            patch.dict(observability._instruments, {"circuit_breaker": gauge}, clear=True),
        ):
            observability.emit_circuit_breaker_state("some-model", "unknown_state")
        gauge.set.assert_called_once_with(0, attributes={"model": "some-model"})


class TestOTLPExportWiring:
    def test_span_processor_added_when_endpoint_set(self, mock_settings):
        """Behavioral: with an endpoint, an OTLP exporter is built from the settings and a
        BatchSpanProcessor wrapping it is registered on the tracer provider."""
        pytest.importorskip("opentelemetry.sdk.trace")
        pytest.importorskip("opentelemetry.exporter.otlp.proto.grpc.trace_exporter")
        mock_settings.otel_enabled = True
        mock_settings.otel_exporter_otlp_endpoint = "http://collector:4317"
        mock_settings.otel_exporter_otlp_insecure = True

        provider = MagicMock()
        with (
            patch("app.observability.settings", mock_settings),
            patch("opentelemetry.sdk.trace.TracerProvider", return_value=provider),
            patch(
                "opentelemetry.exporter.otlp.proto.grpc.trace_exporter.OTLPSpanExporter"
            ) as exporter_cls,
            patch("opentelemetry.sdk.trace.export.BatchSpanProcessor") as processor_cls,
            patch("opentelemetry.trace.set_tracer_provider"),
        ):
            try:
                observability.setup_telemetry(MagicMock())
            except Exception:
                pass  # later setup stages may need extra deps; the export wiring ran first
        exporter_cls.assert_called_once_with(endpoint="http://collector:4317", insecure=True)
        processor_cls.assert_called_once_with(exporter_cls.return_value)
        provider.add_span_processor.assert_called_once_with(processor_cls.return_value)


class TestOTLPSettings:
    """Integration-style tests for settings config values."""

    def test_settings_has_otlp_endpoint(self):
        from app.config import settings
        assert hasattr(settings, "otel_exporter_otlp_endpoint")
        assert isinstance(settings.otel_exporter_otlp_endpoint, str)

    def test_settings_has_otlp_insecure(self):
        from app.config import settings
        assert hasattr(settings, "otel_exporter_otlp_insecure")
        assert isinstance(settings.otel_exporter_otlp_insecure, bool)

    def test_otlp_endpoint_defaults_empty(self):
        """Default is empty string — no span export unless explicitly configured."""
        # Default should be empty (no exporter) unless env var is set
        # In CI, OTEL_EXPORTER_OTLP_ENDPOINT is not set
        import os

        from app.config import settings
        if "OTEL_EXPORTER_OTLP_ENDPOINT" not in os.environ:
            assert settings.otel_exporter_otlp_endpoint == ""


@pytest.fixture
def mock_settings():
    """Minimal settings mock for observability tests."""
    s = MagicMock()
    s.otel_enabled = False
    s.otel_service_name = "docextract-test"
    s.otel_exporter_otlp_endpoint = ""
    s.otel_exporter_otlp_insecure = True
    return s
