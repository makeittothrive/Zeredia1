"""
Thin AiSensy client.

Everything provider-specific lives in this one file. When the final API
details are settled, the only things that should need touching are:

    * `AiSensyClient.build_payload()`  - the request body shape
    * the AISENSY_* values in the environment (.env)

AiSensy sends *template* messages: the template (and its `{{1}}`, `{{2}}`...
placeholders) is created/approved in the AiSensy dashboard as a "campaign",
and we only supply the campaign name plus the values for those placeholders.
"""
import json
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class AiSensyError(Exception):
    """Raised when a message could not be handed off to AiSensy."""


class AiSensyClient:
    def __init__(self, *, api_url=None, api_key=None, campaign_name=None, source=None, timeout=None):
        self.api_url = api_url or settings.AISENSY_API_URL
        self.api_key = api_key or settings.AISENSY_API_KEY
        self.campaign_name = campaign_name or settings.AISENSY_CAMPAIGN_NAME
        self.source = source or settings.AISENSY_SOURCE
        self.timeout = timeout or settings.AISENSY_TIMEOUT

    def is_configured(self):
        return bool(self.api_url and self.api_key and self.campaign_name)

    # ------------------------------------------------------------------
    # TODO(api): adjust to the final AiSensy API contract if it differs.
    # ------------------------------------------------------------------
    def build_payload(self, *, destination, user_name, template_params):
        return {
            "apiKey": self.api_key,
            "campaignName": self.campaign_name,
            "destination": destination,  # digits with country code, no '+'
            "userName": user_name,
            "source": self.source,
            "templateParams": [str(p) for p in template_params],
            "media": {},
            "buttons": [],
            "carouselCards": [],
            "location": {},
            "attributes": {},
            "paramsFallbackValue": {},
        }

    def send_template(self, *, destination, user_name, template_params):
        """
        Sends one template message. Returns the parsed provider response
        (dict) on success; raises AiSensyError on any failure.
        """
        if not self.is_configured():
            raise AiSensyError("AiSensy is not configured (API URL / key / campaign name missing).")

        payload = self.build_payload(
            destination=destination, user_name=user_name, template_params=template_params
        )

        try:
            resp = requests.post(
                self.api_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AiSensyError(f"Network error calling AiSensy: {exc}") from exc

        try:
            body = resp.json()
        except ValueError:
            body = {"raw": resp.text[:1000]}

        if not resp.ok:
            # Never log the payload - it contains the API key.
            raise AiSensyError(f"AiSensy returned HTTP {resp.status_code}: {json.dumps(body)[:500]}")

        logger.info("AiSensy accepted WhatsApp message to ...%s", destination[-4:])
        return body
