# Provider readiness

| Provider | Mode | Requirement | Status |
|---|---|---|---|
| Sarvam | Optional live | Server-side API key, consent, quota | Live access unverified |
| Gmail | Simulation | Authorized OAuth or SMTP account | Live access unverified |
| Twilio SMS | Simulation | Approved sender and eligible recipient | Live access unverified |
| Twilio WhatsApp | Simulation | Sandbox enrollment and active session | Live access unverified |

Record actual pricing, quota, consent and masked recipient evidence with the account owner before any live trial. No live messages have been sent. The speech adapter currently accepts bounded PCM WAV clips up to 30 seconds and 2 MiB. Other formats require conversion or an agreed extension. Provider confidence is unavailable in this adapter, so all transcripts require review.

Sarvam integration follows the [REST reference](https://docs.sarvam.ai/api-reference/speech-to-text/transcribe).
