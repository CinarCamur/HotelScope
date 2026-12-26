# HotelScope

HotelScope helps hotel staff turn guest reviews into actionable complaints. A manager should be able to trace each complaint to the original review, see which department should handle it, and spot issues that recur across reviews.

## First working demo

1. A staff member enters a review manually and labels its source, such as Google, Booking.com or Tripadvisor. The source describes where the review came from. The demo has no live connection to those platforms.
2. Save the original review before analysis. Keep the text available if analysis fails.
3. Identify complaints and route clear cases using the [analysis policy](ARCHITECTURE.md#analysis-policy). One review can produce zero, one or several complaints.
4. Show the original review, analysis status and each complaint with its department and severity. Keep unresolved cases visible for staff.

## Examples for acceptance tests

| Guest feedback | Expected outcome |
| --- | --- |
| “Everyone was helpful.” | Keep the review. Create no complaint. |
| “The AC stopped working.” | Route a clear single issue to maintenance. |
| “The room was spotless, but the shower leaks.” | Route the leak only. Praise is not a second complaint. |
| “The sheets were dirty and the AC was broken.” | Escalate for separation into housekeeping and maintenance complaints, both linked to the same review. |
| “It happened again.” | Avoid guessing a department. Preserve uncertainty if further analysis cannot resolve it. |

These examples describe intended behavior. Department names are illustrative until the team agrees on a taxonomy.

## Complaint management (confirmed scope)

Staff can view and update the status of each complaint from Open through In Progress to Resolved. Track this status separately from the review's AI analysis status. Each complaint stays linked to its original review.

For example, if one review reports dirty sheets and a broken AC unit, housekeeping can resolve the sheets complaint while the AC complaint remains In Progress.

## Scope after the first demo

Group similar complaints, highlight recurring issues and add sentiment analysis and summaries for managers. Keep separate guest reports traceable when grouping them. Live platform integrations, multi-hotel administration and model training are outside the first demo. Use synthetic examples in the public repository.

For the development workflow, see [AGENTS.md](AGENTS.md).
