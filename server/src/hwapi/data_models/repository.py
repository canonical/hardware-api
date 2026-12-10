# Copyright 2024 Canonical Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License version
# 3, as published by the Free Software Foundation.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
# Written by:
#        Nadzeya Hutsko <nadzeya.hutsko@canonical.com>
"""Functions for working with the DB using SQLAlchemy ORM"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import Session, selectinload

from hwapi.data_models import models
from hwapi.data_models.enums import DeviceCategory

# Leading characters of a board identifier for prefix-based matching (board revisions).
BOARD_NAME_PREFIX_LENGTH = 3


def _clean_vendor_name(name: str):
    """Remove "Inc"/"Inc." substring from vendor name and leading whitespaces"""
    return name.replace("Inc.", "").replace("Inc", "").strip().lower()


def _escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE wildcards for literal case-insensitive matching."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def get_or_create(
    db: Session,
    model: type[models.Base],
    defaults: dict[str, Any] | None = None,
    **kwargs,
) -> tuple:
    """
    Retrieves an object from the database based on the provided kwargs. If it doesn't
    exist, it creates the object using both the kwargs and any additional default
    attributes provided.

    :param db: Database session
    :param model: SQLAlchemy Model class
    :param defaults: Dictionary of default values to initialise the model
    :param kwargs: Keyword arguments corresponding to the model's attributes used for
                   lookup and creation
    :return: A tuple of (instance, created), where `created` is a boolean indicating
             whether the instance was created in this call
    """
    stmt = select(model).filter_by(**kwargs)
    instance = db.execute(stmt).scalars().first()
    if instance:
        return instance, False

    if defaults is not None:
        kwargs.update(defaults)

    instance = model(**kwargs)
    db.add(instance)
    db.commit()
    return instance, True


def get_release_object(db: Session, os_version, os_codename) -> models.Release | None:
    """Return release object matching given codename and version"""
    stmt = select(models.Release).filter_by(release=os_version, codename=os_codename)
    return db.execute(stmt).scalars().first()


def get_vendor_by_name(db: Session, name: str) -> models.Vendor | None:
    """Find vendor by name (cleaned-up)"""
    clean_name = f"%{_clean_vendor_name(name)}%"
    stmt = select(models.Vendor).where(models.Vendor.name.ilike(clean_name))
    return db.execute(stmt).scalars().first()


def get_board(db: Session, vendor_name: str, product_name: str) -> models.Device | None:
    """Return device object matching given board data.

    Board name matching is relaxed to a prefix match: revisions of a board
    share a common leading prefix (see ``BOARD_NAME_PREFIX_LENGTH``). If the
    product name is shorter than the prefix length, an exact (full-string) match
    is used to avoid over-broad matching.
    """
    if len(product_name) >= BOARD_NAME_PREFIX_LENGTH:
        prefix = _escape_like_pattern(product_name[:BOARD_NAME_PREFIX_LENGTH])
        name_filter = models.Device.name.ilike(f"{prefix}%", escape="\\")
    else:
        name_filter = models.Device.name.ilike(
            _escape_like_pattern(product_name), escape="\\"
        )
    stmt = (
        select(models.Device)
        .join(models.Vendor)
        .where(
            and_(
                models.Vendor.name.ilike(f"%{_clean_vendor_name(vendor_name)}%"),
                name_filter,
                models.Device.category.in_(
                    [
                        DeviceCategory.BOARD.value,
                        DeviceCategory.SYSTEM.value,
                        DeviceCategory.OTHER.value,
                    ]
                ),
            )
        )
    )
    return db.execute(stmt).scalars().first()


def get_bios_list(db: Session, vendor_name: str, version: str) -> Sequence[models.Bios]:
    """Return a list of bios objects matching the given vendor name and version"""
    stmt = (
        select(models.Bios)
        .join(models.Vendor)
        .where(
            and_(
                models.Vendor.name.ilike(f"%{_clean_vendor_name(vendor_name)}%"),
                models.Bios.version.ilike(version),
            )
        )
    )

    return db.execute(stmt).scalars().all()


def get_machine_with_same_hardware_params(
    db: Session,
    arch: str,
    board: models.Device | None,
    bios_ids: list[int],
) -> models.Machine | None:
    """Get a machine that has the given arch, mobo, and bios.

    Board and BIOS matching are relaxed: if ``board`` is ``None`` no board filter
    is applied, and if ``bios_ids`` is empty no BIOS filter is applied. This
    allows machines to still be matched when their board part number or BIOS
    version has drifted from the certified report (e.g. board revisions or BIOS
    updates).
    """
    if board is None and not bios_ids:
        return None
    stmt = (
        select(models.Machine)
        .select_from(models.Machine)
        .join(models.Certificate)
        .join(models.Report, models.Certificate.reports)
        .filter(models.Report.architecture == arch)
        .order_by(models.Certificate.created_at.desc())
    )

    if board is not None:
        stmt = stmt.join(models.Device, models.Report.devices).filter(
            models.Device.id == board.id
        )

    if bios_ids:
        stmt = stmt.filter(models.Report.bios_id.in_(bios_ids))

    machine = db.execute(stmt.distinct()).scalars().first()
    return machine


def get_machine_by_vendor_and_model(
    db: Session, arch: str, vendor_name: str, model: str
) -> models.Machine | None:
    """Get a certified machine for the given arch whose platform and vendor match.

    Used as a fallback when the exact board cannot be found, so that board
    part-number variants of the same platform still resolve to their certificate.

    Platform name matching is relaxed: the vendor may be prefixed on the
    client-provided model (e.g. "Dell Pro Max 16 MC16250") while C3 stores
    only the bare platform name (e.g. "Pro Max 16 MC16250"). We try the
    stripped form when an exact match on the original name fails.

    C3 platform names also frequently carry a qualifier or year that
    is not part of the SMBIOS model reported by the client. The client model is
    therefore matched as a prefix of the platform name.
    """
    escaped_vendor_name = _escape_like_pattern(_clean_vendor_name(vendor_name))

    def _find_by_platform(platform_pattern: str) -> models.Machine | None:
        pattern = platform_pattern.strip()
        if not pattern:
            return None
        escaped_pattern = _escape_like_pattern(pattern)
        stmt = (
            select(models.Machine)
            .select_from(models.Machine)
            .join(models.Configuration)
            .join(models.Platform)
            .join(models.Vendor)
            .join(models.Certificate)
            .join(models.Report, models.Certificate.reports)
            .filter(
                and_(
                    models.Report.architecture == arch,
                    models.Vendor.name.ilike(f"%{escaped_vendor_name}%", escape="\\"),
                    models.Platform.name.ilike(f"{escaped_pattern}%", escape="\\"),
                )
            )
        )
        return db.execute(stmt.distinct()).scalars().first()

    machine = _find_by_platform(model)
    if machine is not None:
        return machine

    clean_vendor = _clean_vendor_name(vendor_name)
    if clean_vendor:
        stripped = model.strip()
        for prefix in (vendor_name, clean_vendor):
            prefix_lower = prefix.lower()
            if stripped.lower().startswith(prefix_lower):
                stripped_model = stripped[len(prefix_lower) :].strip()
                if stripped_model:
                    machine = _find_by_platform(stripped_model)
                    if machine is not None:
                        return machine

    return None


def get_machine_by_canonical_id(
    db: Session, canonical_id: str
) -> models.Machine | None:
    stmt = select(models.Machine).where(models.Machine.canonical_id == canonical_id)
    return db.execute(stmt).scalars().first()


def get_machine_architecture(db: Session, machine_id: int) -> str:
    """
    Retrieve the architecture from the latest certificate and the latest report for the specified machine.

    :param db: SQLAlchemy Session instance.
    :param machine_id: integer ID of the machine.
    :return: architecture string if found, None otherwise.
    """
    stmt = (
        select(models.Report.architecture)
        .join(models.Certificate)
        .join(models.Machine)
        .where(models.Machine.id == machine_id)
        .order_by(models.Certificate.created_at.desc())
    )
    result = db.execute(stmt).scalars().first()
    return result if result else ""


def get_machine_bios(db: Session, machine_id: int) -> models.Bios | None:
    """
    Retrieve the BIOS associated with a given machine.

    :param db: Database session
    :param machine_id: ID of the machine
    :return: BIOS object if found, None otherwise
    """
    stmt = (
        select(models.Bios)
        .join(models.Report, models.Bios.id == models.Report.bios_id)
        .join(models.Certificate, models.Report.certificate_id == models.Certificate.id)
        .join(models.Machine, models.Certificate.machine_id == models.Machine.id)
        .where(models.Machine.id == machine_id)
        .order_by(models.Certificate.created_at.desc())
    )

    return db.execute(stmt).scalars().first()


def get_certificate_by_name(
    db: Session, machine_id: int, cert_name: str
) -> models.Certificate | None:
    stmt = select(models.Certificate).where(
        and_(
            models.Certificate.name == cert_name,
            models.Certificate.machine_id == machine_id,
        )
    )
    return db.execute(stmt).scalars().first()


def get_cpu_for_machine(db: Session, machine_id: int) -> models.Device | None:
    """
    Retrieve the CPU for the given machine based on the latest report.

    :param db: SQLAlchemy Session instance.
    :param machine_id: integer ID of the machine.
    :return: CPU object if found, None otherwise.
    """
    stmt = (
        select(models.Device)
        .select_from(models.Machine)
        .join(models.Certificate, models.Machine.certificates)
        .join(models.Report, models.Certificate.reports)
        .join(models.Device, models.Report.devices)
        .where(
            and_(
                models.Machine.id == machine_id,
                models.Device.category == DeviceCategory.PROCESSOR,
            )
        )
        .options(selectinload(models.Device.vendor))
        .order_by(models.Certificate.created_at.desc())
    )
    return db.execute(stmt).scalars().first()


def get_board_for_machine(db: Session, machine_id: int) -> models.Device | None:
    """Retrieve the board for the given machine based on the latest report.

    Used to backfill the board in the response when the request's board could
    not be matched (relaxed board matching), so responses still describe the
    certified machine's board.

    :param db: SQLAlchemy Session instance.
    :param machine_id: integer ID of the machine.
    :return: board Device object if found, None otherwise.
    """
    stmt = (
        select(models.Device)
        .select_from(models.Machine)
        .join(models.Certificate, models.Machine.certificates)
        .join(models.Report, models.Certificate.reports)
        .join(models.Device, models.Report.devices)
        .where(
            and_(
                models.Machine.id == machine_id,
                models.Device.category == DeviceCategory.BOARD,
            )
        )
        .options(selectinload(models.Device.vendor))
        .order_by(models.Certificate.created_at.desc())
    )
    return db.execute(stmt).scalars().first()


def get_releases_and_kernels_for_machine(
    db: Session, machine_id: int
) -> tuple[list[models.Release], list[models.Kernel]]:
    """
    Retrieve all distinct releases and their corresponding kernel information for which a
    given machine has been certified.

    :param db: SQLAlchemy Session instance.
    :param machine_id: integer ID of the machine.
    :returns: a list of tuples, each containing a Release model instance and the kernel version string.
    """
    stmt = (
        select(models.Release, models.Kernel)
        .join(models.Certificate)
        .join(models.Report)
        .join(models.Kernel)
        .where(models.Certificate.machine_id == machine_id)
        .distinct()
    )
    result = db.execute(stmt).all()
    releases = [release for release, _ in result]
    kernels = [kernel for _, kernel in result]
    return releases, kernels


def get_cpu_id_object(db: Session, cpuid: str) -> models.CpuId | None:
    """Find a CpuId record where id_pattern is a substring of the given cpuid"""
    cpuid_lower = cpuid.lower()

    stmt = select(models.CpuId)
    cpuid_objects = db.execute(stmt).scalars()

    # Iterate through the results and find a matching id_pattern
    for cpuid_obj in cpuid_objects:
        if cpuid_obj.id_pattern.lower() in cpuid_lower:
            return cpuid_obj

    return None
