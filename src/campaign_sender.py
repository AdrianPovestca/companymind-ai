"""Campaign sending engine with batching, throttling, personalization, and retry logic."""

import json
import re
import time
import uuid
from typing import Dict, List, Optional

from src.campaign_database import (
    add_campaign_log,
    get_campaign,
    get_campaign_recipients,
    update_campaign_status,
    update_recipient_status,
)
from src.gmail_email_connector import GmailEmailConnector


class TemplateParser:
    """Parse and personalize campaign email templates."""

    PLACEHOLDER_PATTERN = r"\[([A-Z_]+)\]"

    @staticmethod
    def parse(
        template: str,
        data: Dict[str, str],
    ) -> str:
        """Replace supported placeholders with recipient data."""

        if not template:
            return ""

        result = template

        placeholders = re.findall(
            TemplateParser.PLACEHOLDER_PATTERN,
            template,
        )

        for placeholder in placeholders:
            key = placeholder.lower()

            value = data.get(
                key,
                f"[{placeholder}]",
            )

            if value is None:
                value = ""

            result = result.replace(
                f"[{placeholder}]",
                str(value),
            )

        return result

    @staticmethod
    def get_placeholders(
        template: str,
    ) -> List[str]:
        """Return all placeholders used in a template."""

        if not template:
            return []

        return re.findall(
            TemplateParser.PLACEHOLDER_PATTERN,
            template,
        )

    @staticmethod
    def validate_email(
        email: str,
    ) -> bool:
        """Perform basic email address validation."""

        if not email:
            return False

        email = email.strip()

        pattern = (
            r"^[a-zA-Z0-9._%+-]+"
            r"@[a-zA-Z0-9.-]+\."
            r"[a-zA-Z]{2,}$"
        )

        return re.match(
            pattern,
            email,
        ) is not None


class CampaignSender:
    """Send campaigns through Gmail with throttling and retries."""

    # Emails per second.
    SPEED_SETTINGS = {
        "slow": 0.5,
        "normal": 1.0,
        "fast": 2.0,
    }

    def __init__(
        self,
        credentials_path: str = None,
    ):
        """Initialize the campaign sender."""

        self.gmail = GmailEmailConnector(
            credentials_path=credentials_path
        )

        self.credentials_path = (
            credentials_path
        )

    # ------------------------------------------------------------------
    # SPEED
    # ------------------------------------------------------------------

    def get_delay_for_speed(
        self,
        speed_setting: str,
    ) -> float:
        """Return the delay between campaign emails."""

        speed = (
            speed_setting
            or "normal"
        ).lower()

        emails_per_second = (
            self.SPEED_SETTINGS.get(
                speed,
                self.SPEED_SETTINGS["normal"],
            )
        )

        return 1.0 / emails_per_second

    # ------------------------------------------------------------------
    # RECIPIENT VALIDATION
    # ------------------------------------------------------------------

    def validate_recipients(
        self,
        recipients: List[Dict],
    ) -> tuple[
        List[Dict],
        List[Dict],
    ]:
        """Validate recipient emails."""

        valid = []
        invalid = []

        for recipient in recipients:
            email = str(
                recipient.get(
                    "email",
                    "",
                )
                or ""
            ).strip()

            if not email:
                invalid.append(
                    {
                        **recipient,
                        "error": "Empty email",
                    }
                )

            elif not TemplateParser.validate_email(
                email
            ):
                invalid.append(
                    {
                        **recipient,
                        "error": (
                            "Invalid email format"
                        ),
                    }
                )

            else:
                valid.append(
                    recipient
                )

        return valid, invalid

    # ------------------------------------------------------------------
    # SEND ONE EMAIL
    # ------------------------------------------------------------------

    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        sender_email: str = None,
    ) -> tuple[
        bool,
        Optional[str],
    ]:
        """Send one campaign email through Gmail."""

        try:
            message_id = (
                self.gmail.send_email(
                    to_email=to_email,
                    subject=subject,
                    body=body,
                    sender_email=sender_email,
                )
            )

            if not message_id:
                return (
                    False,
                    "Gmail did not return a message ID",
                )

            return (
                True,
                message_id,
            )

        except Exception as exc:
            return (
                False,
                str(exc),
            )

    # ------------------------------------------------------------------
    # SEND WITH RETRIES
    # ------------------------------------------------------------------

    def send_with_retry(
        self,
        to_email: str,
        subject: str,
        body: str,
        sender_email: str,
        max_retries: int,
    ) -> tuple[
        bool,
        Optional[str],
    ]:
        """Send an email and retry temporary failures."""

        try:
            retries = max(
                0,
                int(max_retries),
            )
        except (
            TypeError,
            ValueError,
        ):
            retries = 3

        attempts = retries + 1
        last_error = (
            "Unknown sending error"
        )

        for attempt in range(
            1,
            attempts + 1,
        ):
            success, result = (
                self.send_email(
                    to_email=to_email,
                    subject=subject,
                    body=body,
                    sender_email=sender_email,
                )
            )

            if success:
                return (
                    True,
                    result,
                )

            last_error = (
                result
                or "Unknown sending error"
            )

            if attempt >= attempts:
                break

            # Exponential backoff:
            # 2s, 4s, 8s...
            retry_delay = min(
                2 ** attempt,
                30,
            )

            print(
                f"Campaign send failed for "
                f"{to_email}. "
                f"Retry {attempt}/{retries} "
                f"in {retry_delay}s."
            )

            time.sleep(
                retry_delay
            )

        return (
            False,
            last_error,
        )

    # ------------------------------------------------------------------
    # PERSONALIZATION
    # ------------------------------------------------------------------

    @staticmethod
    def build_personalization_data(
        recipient: Dict,
    ) -> Dict[str, str]:
        """Build template data for one recipient."""

        email = str(
            recipient.get(
                "email",
                "",
            )
            or ""
        ).strip()

        name = str(
            recipient.get(
                "name",
                "",
            )
            or ""
        )

        personal_data = {
            "email": email,
            "name": name,
        }

        extra_data = recipient.get(
            "personalization_data"
        )

        if not extra_data:
            return personal_data

        if isinstance(
            extra_data,
            dict,
        ):
            personal_data.update(
                extra_data
            )
            return personal_data

        try:
            parsed_data = json.loads(
                extra_data
            )

            if isinstance(
                parsed_data,
                dict,
            ):
                personal_data.update(
                    parsed_data
                )

        except (
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            print(
                "Could not parse "
                "personalization data: "
                f"{exc}"
            )

        return personal_data

    # ------------------------------------------------------------------
    # CAMPAIGN PROCESSING
    # ------------------------------------------------------------------

    def process_campaign(
        self,
        campaign_id: str,
        batch_size: int = 50,
        max_retries: int = 3,
    ) -> Dict:
        """
        Process a campaign with batching, throttling,
        personalization, and retries.
        """

        campaign = get_campaign(
            campaign_id
        )

        if not campaign:
            return {
                "error": "Campaign not found"
            }

        campaign_status = (
            campaign.get("status")
        )

        if campaign_status not in (
            "draft",
            "scheduled",
        ):
            return {
                "error": (
                    "Campaign status is "
                    f"{campaign_status}, "
                    "cannot send"
                )
            }

        # --------------------------------------------------------------
        # NORMALIZE SETTINGS
        # --------------------------------------------------------------

        try:
            batch_size = max(
                1,
                int(batch_size),
            )
        except (
            TypeError,
            ValueError,
        ):
            batch_size = 50

        try:
            max_retries = max(
                0,
                int(max_retries),
            )
        except (
            TypeError,
            ValueError,
        ):
            max_retries = 3

        # --------------------------------------------------------------
        # START CAMPAIGN
        # --------------------------------------------------------------

        update_campaign_status(
            campaign_id,
            "started",
        )

        add_campaign_log(
            str(uuid.uuid4()),
            campaign_id,
            "start",
            "Campaign sending started",
        )

        try:
            # ----------------------------------------------------------
            # GET PENDING RECIPIENTS
            # ----------------------------------------------------------

            recipients = (
                get_campaign_recipients(
                    campaign_id,
                    status="pending",
                )
            )

            if not recipients:
                update_campaign_status(
                    campaign_id,
                    "completed",
                )

                add_campaign_log(
                    str(uuid.uuid4()),
                    campaign_id,
                    "complete",
                    "Campaign completed with no pending recipients",
                )

                return {
                    "sent": 0,
                    "failed": 0,
                    "skipped": 0,
                    "total": 0,
                    "failed_emails": [],
                    "error": (
                        "No pending recipients"
                    ),
                }

            # ----------------------------------------------------------
            # VALIDATE
            # ----------------------------------------------------------

            valid_recipients, invalid_recipients = (
                self.validate_recipients(
                    recipients
                )
            )

            for invalid in invalid_recipients:
                recipient_id = invalid.get(
                    "id"
                )

                if recipient_id:
                    update_recipient_status(
                        recipient_id,
                        "failed",
                        invalid.get(
                            "error"
                        ),
                    )

                add_campaign_log(
                    str(uuid.uuid4()),
                    campaign_id,
                    "validation_failed",
                    (
                        "Invalid email: "
                        f"{invalid.get('email', '')}"
                    ),
                )

            # ----------------------------------------------------------
            # CAMPAIGN SETTINGS
            # ----------------------------------------------------------

            speed_setting = (
                campaign.get(
                    "speed_setting",
                    "normal",
                )
                or "normal"
            )

            delay = (
                self.get_delay_for_speed(
                    speed_setting
                )
            )

            subject_template = (
                campaign.get(
                    "subject",
                    "",
                )
                or ""
            )

            body_template = (
                campaign.get(
                    "body",
                    "",
                )
                or ""
            )

            sender_email = (
                campaign.get(
                    "sender_email",
                    "",
                )
                or ""
            ).strip()

            stats = {
                "sent": 0,
                "failed": 0,
                "skipped": len(
                    invalid_recipients
                ),
                "total": len(
                    recipients
                ),
                "failed_emails": [],
            }

            # ----------------------------------------------------------
            # SEND IN BATCHES
            # ----------------------------------------------------------

            total_valid = len(
                valid_recipients
            )

            for batch_start in range(
                0,
                total_valid,
                batch_size,
            ):
                batch = valid_recipients[
                    batch_start:
                    batch_start + batch_size
                ]

                print(
                    "Processing campaign batch "
                    f"{(batch_start // batch_size) + 1}: "
                    f"{len(batch)} recipient(s)"
                )

                for index, recipient in enumerate(
                    batch
                ):
                    recipient_id = recipient.get(
                        "id"
                    )

                    email = str(
                        recipient.get(
                            "email",
                            "",
                        )
                        or ""
                    ).strip()

                    if not email:
                        stats["failed"] += 1
                        stats[
                            "failed_emails"
                        ].append(
                            {
                                "email": email,
                                "error": (
                                    "Missing email"
                                ),
                            }
                        )
                        continue

                    # --------------------------------------------------
                    # PERSONALIZATION
                    # --------------------------------------------------

                    personal_data = (
                        self.build_personalization_data(
                            recipient
                        )
                    )

                    subject = (
                        TemplateParser.parse(
                            subject_template,
                            personal_data,
                        )
                    )

                    body = (
                        TemplateParser.parse(
                            body_template,
                            personal_data,
                        )
                    )

                    # --------------------------------------------------
                    # SEND
                    # --------------------------------------------------

                    success, message_id = (
                        self.send_with_retry(
                            to_email=email,
                            subject=subject,
                            body=body,
                            sender_email=sender_email,
                            max_retries=max_retries,
                        )
                    )

                    if success:
                        if recipient_id:
                            update_recipient_status(
                                recipient_id,
                                "sent",
                            )

                        stats["sent"] += 1

                        add_campaign_log(
                            str(uuid.uuid4()),
                            campaign_id,
                            "sent",
                            (
                                f"Email sent to {email} "
                                f"(message_id: {message_id})"
                            ),
                        )

                    else:
                        if recipient_id:
                            update_recipient_status(
                                recipient_id,
                                "failed",
                                message_id,
                            )

                        stats["failed"] += 1

                        stats[
                            "failed_emails"
                        ].append(
                            {
                                "email": email,
                                "error": (
                                    message_id
                                    or "Unknown error"
                                ),
                            }
                        )

                        add_campaign_log(
                            str(uuid.uuid4()),
                            campaign_id,
                            "send_failed",
                            (
                                f"Failed to send to {email}: "
                                f"{message_id}"
                            ),
                        )

                    # --------------------------------------------------
                    # THROTTLING
                    # --------------------------------------------------

                    is_last_email = (
                        batch_start
                        + index
                        + 1
                        >= total_valid
                    )

                    if not is_last_email:
                        time.sleep(
                            delay
                        )

            # ----------------------------------------------------------
            # COMPLETE
            # ----------------------------------------------------------

            update_campaign_status(
                campaign_id,
                "completed",
            )

            add_campaign_log(
                str(uuid.uuid4()),
                campaign_id,
                "complete",
                (
                    "Campaign completed: "
                    f"{stats['sent']} sent, "
                    f"{stats['failed']} failed, "
                    f"{stats['skipped']} skipped"
                ),
            )

            return stats

        except Exception as exc:
            # ----------------------------------------------------------
            # FAIL SAFELY
            # ----------------------------------------------------------

            error_message = str(exc)

            print(
                "Campaign processing failed: "
                f"{error_message}"
            )

            update_campaign_status(
                campaign_id,
                "failed",
            )

            add_campaign_log(
                str(uuid.uuid4()),
                campaign_id,
                "error",
                (
                    "Campaign processing failed: "
                    f"{error_message}"
                ),
            )

            return {
                "error": error_message,
                "sent": 0,
                "failed": 0,
                "skipped": 0,
                "total": len(
                    recipients
                )
                if "recipients" in locals()
                else 0,
                "failed_emails": [],
            }
