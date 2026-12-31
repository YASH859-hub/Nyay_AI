# Notification events

Supported templates are grievance_registered, grievance_assigned, sla_warning, resolution_proposed and grievance_reopened. English, Hindi and Marathi templates live in ../n8n/templates. Each channel uses an independent delivery ID and a fixed mock alias. Samples contain synthetic identifiers only.

A failed SMS may be retried with the same delivery ID and payload. Successful email and WhatsApp deliveries remain unchanged. Reconcile ambiguous delivery state before retrying. The dispatcher owns retry scheduling.
