# Lesson: Multi-Sheet HTTP Prompt & Delimiter Mismatch Fallback (M2)

- Never silently substitute a connector's default `sheet_name` on `POST /api/runs` when an uploaded `.xlsx` workbook has multiple sheets and the operator omitted `selected_sheet` — HTTP uploads must enforce `422 SHEET_SELECTION_REQUIRED` per `ui/api-contract.json` so operators explicitly confirm the target tab.
- Never blindly apply a connector's `configured_delimiter` when that character is absent from every sample line of an uploaded delimited file — fall back to delimiter sniffing so a comma-separated CSV uploaded under a pipe-delimited Class D connector does not collapse into a single malformed column.
