# Local n8n simulation

Import the three JSON files in workflows into an isolated n8n instance. Configure a separate header-auth credential on each webhook. Set N8N_EVENT_SECRET and N8N_CALLBACK_SECRET on the simulator using distinct strong secrets outside Git. Set N8N_SIMULATOR_DB to a persistent SQLite path. Never use directory contacts.

Run the simulator with `python -m uvicorn backend.app.automation.mock_api:app --host 0.0.0.0 --port 8000` inside the private service network. Set SIMULATE_SMS_FAILURE=1 for the failure rehearsal, then remove it to retry the same SMS. The workflows expect the service name notification-simulator and a backend callback at /api/v1/callbacks/n8n. Yash must integrate the authenticated callback and dispatcher before enabling the workflows. No external messages are sent.

Persist n8n's data volume and N8N_ENCRYPTION_KEY outside Git across restarts. Export sanitized workflows, import into a separate instance, and verify credential access after restart. The workflow exports omit credentials and need reconfiguration in the isolated instance.
