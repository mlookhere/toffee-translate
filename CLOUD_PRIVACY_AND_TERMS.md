# Cloud privacy, keys and deployment modes

This document is operational guidance, not legal advice. Provider terms change; verify current terms before commercial deployment.

## Google Cloud Translation NMT / Translation LLM

The recommended cloud translation path uses Google Cloud Translation. Setup requires a Google Cloud project, the Cloud Translation API enabled, and credentials.

ToffeeTranslate's Basic/v2 integration can use:

- NMT with model `nmt`;
- Translation LLM with the full resource name `projects/PROJECT_ID/locations/global/models/general/translation-llm`.

Use a dedicated API key for ToffeeTranslate. In Google Cloud Console, restrict it to the Cloud Translation API and restrict application use to the VPS public IP whenever practical. Never commit the key to source control.

Official documentation:

- https://docs.cloud.google.com/translate/docs/setup
- https://docs.cloud.google.com/translate/docs/reference/rest/v2/translate
- https://docs.cloud.google.com/translate/docs/translation-llm
- https://docs.cloud.google.com/docs/authentication/api-keys

## Gemini Developer API — optional contextual boost

Gemini is **not required** for the recommended general-audience pipeline. Google Translation LLM + local Qwen remain available when `GEMINI_API_KEY` is blank.

As of this v1.7 release, current Gemini Developer API terms say API Clients must not be directed toward or likely accessed by people under 18. That matters for general-purpose Discord communities. Do not enable Gemini merely because a free key is available if your deployment does not satisfy the current terms.

Current terms also distinguish unpaid and paid data handling. Under the current terms, unpaid service content can be used to improve Google products and human reviewers may process API input/output. With a Cloud Billing account active for Gemini API usage, Google says prompts/responses are not used to improve its products, subject to the applicable data-processing/abuse-monitoring provisions.

For an eligible production deployment:

1. use a current Gemini authorization/auth key from Google AI Studio;
2. use a billing-enabled project when appropriate for your data-handling requirements;
3. restrict the key to the Gemini API and the VPS IP where supported;
4. keep `store=false` (ToffeeTranslate already sends this);
5. periodically re-check provider terms.

Official documentation/terms:

- https://ai.google.dev/gemini-api/docs/api-key
- https://ai.google.dev/gemini-api/terms
- https://ai.google.dev/gemini-api/docs/zdr

## DeepL — optional redundancy

DeepL is optional. If configured, ToffeeTranslate can use its latency-optimized model as an alternate fast provider. It is not required for Google + local deployments.

Official API reference:

- https://developers.deepl.com/api-reference/translate/request-translation

## Local-only mode

Set:

```dotenv
ENABLE_CLOUD_BOOST=false
FAST_CLOUD_PROVIDER=local
QUALITY_CLOUD_PROVIDER=local
GEMINI_API_KEY=
GOOGLE_TRANSLATE_API_KEY=
DEEPL_API_KEY=
```

Then message text stays on the VPS translation stack after local models/runtimes are installed. Discord itself still processes Discord messages as part of normal Discord service operation.

## Secrets

`.env` contains sensitive credentials. Protect it and its backups. The setup wizard creates a `.env.before-setup-wizard` backup; treat that file as secret too.

Recommended:

- do not sync `.env` to public repositories;
- restrict file ACLs on production systems;
- rotate leaked keys immediately;
- configure billing alerts/quotas for cloud APIs;
- use separate provider keys per environment/customer when productizing the bot.
