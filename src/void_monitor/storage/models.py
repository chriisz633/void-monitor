"""Data models and category constants for the VOID Storage Manager."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# Ordered tuple of (category_id, german_display_label)
STORAGE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("applications", "Anwendungen & Pakete"),
    ("documents", "Dokumente"),
    ("images", "Bilder"),
    ("videos", "Videos"),
    ("music", "Musik"),
    ("archives", "Archive"),
    ("development", "Entwicklungsdateien"),
    ("cache_temp", "Cache & Temporäre Dateien"),
    ("other", "Sonstige Dateien"),
)

CATEGORY_LABELS: dict[str, str] = dict(STORAGE_CATEGORIES)


@dataclass(slots=True)
class DriveInfo:
    """Mounted drive / partition overview entry."""

    device: str
    name: str
    model: str
    mountpoint: str
    fstype: str
    total_bytes: int
    used_bytes: int
    free_bytes: int
    used_percent: float
    drive_type: str  # "NVMe SSD" | "SSD" | "HDD" | "Virtuell"
    is_read_only: bool = False
    is_removable: bool = False


@dataclass(slots=True)
class ScannedFileEntry:
    """Single scanned file with both logical and allocated disk usage."""

    name: str
    path: str
    parent_dir: str
    logical_bytes: int
    allocated_bytes: int
    category: str
    file_type: str
    mtime: float
    is_protected: bool = False


@dataclass(slots=True)
class ScannedDirEntry:
    """Recursively aggregated directory usage entry."""

    name: str
    path: str
    parent_dir: str
    logical_bytes: int
    allocated_bytes: int
    file_count: int
    mtime: float
    is_protected: bool = False


@dataclass(slots=True)
class CategorySummary:
    """Aggregated storage summary for one category."""

    category_id: str
    label: str
    logical_bytes: int = 0
    allocated_bytes: int = 0
    file_count: int = 0
    share_of_used_percent: float = 0.0


MAX_STORED_SCAN_ISSUES: int = 500


@dataclass(slots=True)
class ScanIssue:
    """Structured filesystem scan warning or error entry."""

    path: str
    kind: str  # "permission" | "vanished" | "error"
    exc_type: str
    errno_code: int
    errno_name: str
    message: str


@dataclass(slots=True)
class ScanProgress:
    """Live scan telemetry reported from background worker."""

    current_path: str
    scanned_files: int
    scanned_dirs: int
    logical_bytes: int
    allocated_bytes: int
    permission_errors: int
    skipped_symlinks: int
    skipped_mounts: int
    elapsed_seconds: float
    vanished_count: int = 0
    other_errors: int = 0


@dataclass(slots=True)
class ScanResult:
    """Complete or cancelled filesystem scan result."""

    root_path: str
    completed: bool
    cancelled: bool
    total_logical_bytes: int
    total_allocated_bytes: int
    partition_used_bytes: int
    scanned_files: int
    scanned_dirs: int
    permission_errors: int
    skipped_symlinks: int
    skipped_mounts: int
    elapsed_seconds: float
    top_files: list[ScannedFileEntry] = field(default_factory=list)
    top_dirs: list[ScannedDirEntry] = field(default_factory=list)
    categories: dict[str, CategorySummary] = field(default_factory=dict)
    category_top_files: dict[str, list[ScannedFileEntry]] = field(default_factory=dict)
    installed_packages_bytes: int = 0
    vanished_count: int = 0
    other_errors: int = 0
    is_size_incomplete: bool = False
    issues: list[ScanIssue] = field(default_factory=list)
    issues_truncated: int = 0
    issue_groups: dict[str, int] = field(default_factory=dict)


@dataclass(slots=True)
class BrowserEntry:
    """Directory entry displayed inside the interactive file browser."""

    name: str
    path: str
    is_dir: bool
    is_symlink: bool
    is_protected: bool
    permission_denied: bool
    logical_bytes: int
    allocated_bytes: int
    file_type: str
    mtime: float
    size_known: bool = True


@dataclass(slots=True)
class InstalledPackage:
    """Installed application or package detected via native Linux package managers."""

    name: str
    raw_id: str
    version: str
    manager: str
    size_bytes: Optional[int]
    status: str
    installation_scope: str = "system"
    is_protected: bool = False
    description: str = ""


@dataclass(slots=True)
class UninstallPlan:
    """Verified dry-run uninstallation plan before user confirmation."""

    package: InstalledPackage
    manager: str
    target_id: str
    additional_removals: list[str]
    command_argv: list[str]
    requires_root: bool
    elevation_method: str
    hard_blocked: bool = False
    block_reason: str = ""
    warning: str = ""


@dataclass(slots=True)
class CleanupCandidate:
    """Individual identifiable storage-hog candidate for user-approved deletion."""

    candidate_id: str
    category: str
    name: str
    path: str
    logical_bytes: int
    allocated_bytes: int
    item_count: int
    mtime: float
    writable: bool
    reason: str
