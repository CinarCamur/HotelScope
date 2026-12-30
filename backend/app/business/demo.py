"""Explicit synthetic setup only. Never invoked by migrations or application startup."""

from uuid import UUID

from sqlalchemy import select

from app.models import ComplaintCategory, Department, Hotel, SLAPolicy
from app.models.enums import ComplaintType

from .errors import NotFound
from .sessions import run_write

CATALOG = {
    ("FRONT_OFFICE", "Front Office"): (
        ("CHECK_IN_PROCESS", "Check-in Process"),
        ("CHECK_OUT_PROCESS", "Check-out Process"),
        ("RESERVATION_ISSUES", "Reservation Issues"),
        ("BILLING_PAYMENT", "Billing & Payment"),
        ("RECEPTION_SERVICE", "Reception Service"),
        ("ROOM_ALLOCATION", "Room Allocation"),
    ),
    ("HOUSEKEEPING", "Housekeeping"): (
        ("ROOM_CLEANLINESS", "Room Cleanliness"),
        ("BATHROOM_CLEANLINESS", "Bathroom Cleanliness"),
        ("LINEN_TOWELS", "Linen & Towels"),
        ("MISSING_AMENITIES", "Missing Amenities"),
        ("CLEANING_FREQUENCY", "Cleaning Frequency"),
        ("ODOR_HYGIENE", "Odor & Hygiene"),
    ),
    ("MAINTENANCE", "Maintenance"): (
        ("AIR_CONDITIONING", "Air Conditioning"),
        ("PLUMBING", "Plumbing"),
        ("ELECTRICAL_SYSTEMS", "Electrical Systems"),
        ("FURNITURE_FIXTURES", "Furniture & Fixtures"),
        ("HEATING", "Heating"),
        ("DOORS_LOCKS", "Doors & Locks"),
    ),
    ("FOOD_BEVERAGE", "Food & Beverage"): (
        ("FOOD_QUALITY", "Food Quality"),
        ("FOOD_TEMPERATURE", "Food Temperature"),
        ("MENU_VARIETY", "Menu Variety"),
        ("FOOD_HYGIENE", "Food Hygiene"),
        ("SERVICE_SPEED", "Service Speed"),
        ("DIETARY_REQUIREMENTS", "Dietary Requirements"),
    ),
    ("SECURITY", "Security"): (
        ("LOST_FOUND", "Lost & Found"),
        ("THEFT", "Theft"),
        ("UNAUTHORIZED_ACCESS", "Unauthorized Access"),
        ("GUEST_DISTURBANCE", "Guest Disturbance"),
        ("SAFETY_HAZARDS", "Safety Hazards"),
        ("SECURITY_RESPONSE", "Security Response"),
    ),
    ("GUEST_RELATIONS", "Guest Relations"): (
        ("STAFF_BEHAVIOR", "Staff Behavior"),
        ("COMMUNICATION", "Communication"),
        ("SERVICE_QUALITY", "Service Quality"),
        ("ACCESSIBILITY", "Accessibility"),
        ("UNFULFILLED_REQUESTS", "Unfulfilled Requests"),
        ("GUEST_EXPERIENCE", "Guest Experience"),
    ),
    ("IT", "IT"): (
        ("WI_FI_CONNECTIVITY", "Wi-Fi Connectivity"),
        ("INTERNET_PERFORMANCE", "Internet Performance"),
        ("TELEVISION_MEDIA", "Television & Media"),
        ("TELEPHONE_SYSTEMS", "Telephone Systems"),
        ("DIGITAL_SERVICES", "Digital Services"),
        ("NETWORK_ACCESS", "Network Access"),
    ),
    ("SPA_WELLNESS", "Spa & Wellness"): (
        ("POOL_CLEANLINESS", "Pool Cleanliness"),
        ("POOL_EQUIPMENT", "Pool Equipment"),
        ("SPA_SERVICES", "Spa Services"),
        ("GYM_EQUIPMENT", "Gym Equipment"),
        ("SAUNA_STEAM_ROOM", "Sauna & Steam Room"),
        ("FACILITY_HYGIENE", "Facility Hygiene"),
    ),
    ("TRANSPORTATION", "Transportation"): (
        ("AIRPORT_TRANSFER", "Airport Transfer"),
        ("SHUTTLE_SERVICE", "Shuttle Service"),
        ("PARKING_AVAILABILITY", "Parking Availability"),
        ("VALET_SERVICE", "Valet Service"),
        ("VEHICLE_CONDITION", "Vehicle Condition"),
        ("TRANSPORTATION_DELAYS", "Transportation Delays"),
    ),
}

# First response, operational resolution and improvement target, all in minutes.
TARGETS = {
    "LOW": (60, 1440, 20160),
    "MEDIUM": (30, 240, 10080),
    "HIGH": (10, 60, 4320),
    "CRITICAL": (5, 15, 1440),
}


async def configure_synthetic_hotel(hotel_id: UUID, *, synthetic: bool) -> tuple[str, ...]:
    """Trusted fixture entry point. Report conflicts without changing local customizations."""
    if synthetic is not True:
        raise ValueError("Synthetic setup must be explicitly enabled")

    async def setup(session):
        hotel = await session.scalar(select(Hotel).where(
            Hotel.id == hotel_id, Hotel.is_active, Hotel.deleted_at.is_(None),
        ).with_for_update())
        if hotel is None:
            raise NotFound()
        conflicts = []
        if hotel.working_language is None:
            hotel.working_language = "en"
        departments = {d.code: d for d in await session.scalars(
            select(Department).where(Department.hotel_id == hotel_id)
        )}
        categories = {(c.department_id, c.code): c for c in await session.scalars(
            select(ComplaintCategory).where(ComplaintCategory.hotel_id == hotel_id)
        )}
        for (code, name), entries in CATALOG.items():
            department = departments.get(code)
            if department is None:
                department = Department(hotel_id=hotel_id, code=code, name=name)
                session.add(department)
                await session.flush()
            elif department.name != name:
                conflicts.append(code)
                continue
            if not department.is_active or department.deleted_at is not None:
                continue
            for key, label in entries:
                existing = categories.get((department.id, key))
                if existing is None:
                    session.add(ComplaintCategory(hotel_id=hotel_id, department_id=department.id,
                                                  code=key, name=label))
                elif existing.name != label:
                    conflicts.append(f"{code}/{key}")

        policies = {(p.severity, p.complaint_type) for p in await session.scalars(
            select(SLAPolicy).where(SLAPolicy.hotel_id == hotel_id)
        )}
        for severity, (response, resolution, improvement) in TARGETS.items():
            for kind, target in ((ComplaintType.OPERATIONAL, resolution),
                                 (ComplaintType.IMPROVEMENT, improvement)):
                if (severity, kind) not in policies:
                    session.add(SLAPolicy(hotel_id=hotel_id, severity=severity, complaint_type=kind,
                                          response_time_minutes=response,
                                          resolution_time_minutes=target))
        return tuple(conflicts)

    return await run_write(setup)
