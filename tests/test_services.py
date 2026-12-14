"""Tests for Phase 6: Real systemd integration (list, logs, status, validation, privilege handling)."""

from __future__ import annotations

import pytest

from void_monitor.services.systemd import SystemdManager


@pytest.mark.asyncio
async def test_list_real_system_services() -> None:
    mgr = SystemdManager(scope="system")
    assert mgr.is_available
    services = await mgr.list_services()
    assert len(services) > 5
    assert all(s.name.endswith(".service") for s in services)
    # At least one active service should exist on a live systemd Linux host
    assert any(s.is_active for s in services)


@pytest.mark.asyncio
async def test_list_real_user_services() -> None:
    mgr = SystemdManager(scope="user")
    services = await mgr.list_services()
    assert isinstance(services, list)


@pytest.mark.asyncio
async def test_service_logs_and_status() -> None:
    mgr = SystemdManager(scope="system")
    services = await mgr.list_services()
    active = next((s for s in services if s.is_active), services[0])

    status_res = await mgr.get_status_text(active.name)
    assert status_res.ok
    assert active.name in status_res.details or "Loaded:" in status_res.details

    log_res = await mgr.get_logs(active.name, lines=10)
    assert log_res.ok
    assert isinstance(log_res.details, str)


@pytest.mark.asyncio
async def test_service_validation_and_safe_non_root_rejection() -> None:
    mgr = SystemdManager(scope="system", elevation="none")

    # Reject bad unit name / injection attempt
    bad = await mgr.execute_action("--malicious", "restart")
    assert not bad.ok
    assert "Ungültiger" in bad.message

    # Reject unknown action
    bad_act = await mgr.execute_action("ssh.service", "destroy")
    assert not bad_act.ok

    # Non-root with elevation="none" fails cleanly with clear guidance instead of hanging
    perm = await mgr.execute_action("ssh.service", "restart")
    assert not perm.ok
    assert "Berechtigung" in perm.message or "Root" in perm.message
