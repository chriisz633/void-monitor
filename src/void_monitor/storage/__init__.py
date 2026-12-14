"""Storage Manager subsystem for VOID System Monitor."""

from void_monitor.storage.analyzer import (
    PROTECTED_SYSTEM_DIRS,
    VIRTUAL_SYSTEM_DIRS,
    StorageAnalyzer,
    categorize_file,
    compute_allocated_bytes,
    is_protected_system_path,
    is_virtual_fs_path,
    sort_dir_entries,
    sort_file_entries,
)
from void_monitor.storage.browser import DirectoryBrowser
from void_monitor.storage.cleanup import (
    CleanupScanner,
    delete_cleanup_candidate,
    is_safe_cleanup_target,
)
from void_monitor.storage.drives import list_drives
from void_monitor.storage.models import (
    STORAGE_CATEGORIES,
    BrowserEntry,
    CategorySummary,
    CleanupCandidate,
    DriveInfo,
    InstalledPackage,
    ScanProgress,
    ScanResult,
    ScannedDirEntry,
    ScannedFileEntry,
    UninstallPlan,
)
from void_monitor.storage.packages import SoftwareManager, validate_package_id

__all__ = [
    "STORAGE_CATEGORIES",
    "VIRTUAL_SYSTEM_DIRS",
    "PROTECTED_SYSTEM_DIRS",
    "DriveInfo",
    "ScannedFileEntry",
    "ScannedDirEntry",
    "CategorySummary",
    "ScanProgress",
    "ScanResult",
    "BrowserEntry",
    "InstalledPackage",
    "UninstallPlan",
    "CleanupCandidate",
    "list_drives",
    "StorageAnalyzer",
    "DirectoryBrowser",
    "SoftwareManager",
    "CleanupScanner",
    "categorize_file",
    "compute_allocated_bytes",
    "is_virtual_fs_path",
    "is_protected_system_path",
    "sort_file_entries",
    "sort_dir_entries",
    "validate_package_id",
    "is_safe_cleanup_target",
    "delete_cleanup_candidate",
]
