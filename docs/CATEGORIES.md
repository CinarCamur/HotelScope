# Starter catalog

Approved demo labels for one hotel. The [explicit synthetic setup](ANALYSIS.md#synthetic-demonstration) uses the following v1.3 codes. Use these English labels to initialize hotel-owned records. Managers can create and deactivate categories. Each category belongs to exactly one department. Repeated setup must preserve existing edits and avoid duplicate rows. Do not seed real hotel data.

| Department code and label | Six category codes and labels |
| --- | --- |
| `FRONT_OFFICE` Front Office | `CHECK_IN_PROCESS` Check-in Process, `CHECK_OUT_PROCESS` Check-out Process, `RESERVATION_ISSUES` Reservation Issues, `BILLING_PAYMENT` Billing & Payment, `RECEPTION_SERVICE` Reception Service, `ROOM_ALLOCATION` Room Allocation |
| `HOUSEKEEPING` Housekeeping | `ROOM_CLEANLINESS` Room Cleanliness, `BATHROOM_CLEANLINESS` Bathroom Cleanliness, `LINEN_TOWELS` Linen & Towels, `MISSING_AMENITIES` Missing Amenities, `CLEANING_FREQUENCY` Cleaning Frequency, `ODOR_HYGIENE` Odor & Hygiene |
| `MAINTENANCE` Maintenance | `AIR_CONDITIONING` Air Conditioning, `PLUMBING` Plumbing, `ELECTRICAL_SYSTEMS` Electrical Systems, `FURNITURE_FIXTURES` Furniture & Fixtures, `HEATING` Heating, `DOORS_LOCKS` Doors & Locks |
| `FOOD_BEVERAGE` Food & Beverage | `FOOD_QUALITY` Food Quality, `FOOD_TEMPERATURE` Food Temperature, `MENU_VARIETY` Menu Variety, `FOOD_HYGIENE` Food Hygiene, `SERVICE_SPEED` Service Speed, `DIETARY_REQUIREMENTS` Dietary Requirements |
| `SECURITY` Security | `LOST_FOUND` Lost & Found, `THEFT` Theft, `UNAUTHORIZED_ACCESS` Unauthorized Access, `GUEST_DISTURBANCE` Guest Disturbance, `SAFETY_HAZARDS` Safety Hazards, `SECURITY_RESPONSE` Security Response |
| `GUEST_RELATIONS` Guest Relations | `STAFF_BEHAVIOR` Staff Behavior, `COMMUNICATION` Communication, `SERVICE_QUALITY` Service Quality, `ACCESSIBILITY` Accessibility, `UNFULFILLED_REQUESTS` Unfulfilled Requests, `GUEST_EXPERIENCE` Guest Experience |
| `IT` IT | `WI_FI_CONNECTIVITY` Wi-Fi Connectivity, `INTERNET_PERFORMANCE` Internet Performance, `TELEVISION_MEDIA` Television & Media, `TELEPHONE_SYSTEMS` Telephone Systems, `DIGITAL_SERVICES` Digital Services, `NETWORK_ACCESS` Network Access |
| `SPA_WELLNESS` Spa & Wellness | `POOL_CLEANLINESS` Pool Cleanliness, `POOL_EQUIPMENT` Pool Equipment, `SPA_SERVICES` Spa Services, `GYM_EQUIPMENT` Gym Equipment, `SAUNA_STEAM_ROOM` Sauna & Steam Room, `FACILITY_HYGIENE` Facility Hygiene |
| `TRANSPORTATION` Transportation | `AIRPORT_TRANSFER` Airport Transfer, `SHUTTLE_SERVICE` Shuttle Service, `PARKING_AVAILABILITY` Parking Availability, `VALET_SERVICE` Valet Service, `VEHICLE_CONDITION` Vehicle Condition, `TRANSPORTATION_DELAYS` Transportation Delays |

## Routing examples

- A shower leak goes to Maintenance / Plumbing. A dirty shower goes to Housekeeping / Bathroom Cleanliness.
- Cold soup goes to Food & Beverage / Food Temperature. Limited vegan options point to Dietary Requirements.
- Wi-Fi disconnections point to Wi-Fi Connectivity. A stable but slow connection points to Internet Performance.
- If the department is clear but no category fits, retain the department and leave category null. Never invent a category.
- If ownership is unclear, leave the issue unassigned for the hotel manager. Guest Relations is a real department, never a fallback. An unresolved AI prediction alone need not create a ticket.

Retired categories remain available for historical reporting. Reject new selections of inactive or foreign categories. On transfer clear incompatible categories and record the previous choice.

## Setup and routing contract

Use immutable uppercase codes as keys within hotel for departments and within hotel and department for categories. Resolve IDs locally. Under the exclusive hotel lock, insert missing records in parent order for the selected synthetic hotel. Skip existing keys, including retired ones, without resetting names or flags. Flag conflicting existing meanings for explicit review. Do not add categories to a retired department. Run separately from the global lookup migration. A second clean setup still yields nine departments and 54 categories. Verify two hotels can share codes without sharing IDs.

Prefer the actionable service over a generic symptom. A blocked drain causing odor is Plumbing. Soiled surroundings are Odor & Hygiene. Delayed check-in belongs to Front Office, while abusive conduct belongs to Guest Relations. Distinguish Wi-Fi authentication (Network Access) from disconnections and slow service. A failed pool pump starts with Pool Equipment. An urgent hazard and its repair may require separate, independently actionable issues. Unauthorized entry and a broken physical lock likewise have distinct owners. Shuttle lateness is Transportation Delays. Match dietary restrictions before general Menu Variety.

Department and category describe ownership. A cold meal needs an OPERATIONAL replacement. A lasting menu change is an IMPROVEMENT. Stay status, source and severity do not decide type. Keep the [two-layer policy](../ARCHITECTURE.md#analysis-policy) intact. Existing manual work always requires [comparison](BUSINESS_LOGIC.md#classification-and-analysis).
