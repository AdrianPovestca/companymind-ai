"""Campaign sending engine with batching, throttling, personalization,
retry logic, and persistent database-backed email attachments.
"""

import json
import os
import re
import shutil
import tempfile
import time
import uuid
from typing import Dict, List, Optional

from src.campaign_database import (
    add_campaign_log,
    get_campaign,
    get_campaign_attachment_files,
    get_campaign_recipients,
    update_campaign_status,
    update_recipient_status,
)
from src.gmail_email_connector import GmailEmailConnector
from src.gmail_accounts import get_gmail_account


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
    """Send campaigns through Gmail with throttling,
    retries, personalization, and persistent attachments.
    """

    # Emails per second.
    SPEED_SETTINGS = {
        "slow": 0.5,
        "normal": 1.0,
        "fast": 2.0,
    }

    # Supported campaign attachment types.
    ALLOWED_ATTACHMENT_EXTENSIONS = {
        ".pdf",
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
    }

    # 20 MB application limit.
    # This leaves room for MIME/base64 overhead
    # before Gmail's general attachment limit.
    MAX_ATTACHMENT_SIZE = 20 * 1024 * 1024

    # Maximum combined attachment size.
    MAX_TOTAL_ATTACHMENT_SIZE = 20 * 1024 * 1024

    def __init__(
        self,
        credentials_path: str = None,
        account_id: int = None,
        workspace_id: int = None,
    ):
        """Initialize the campaign sender for one Gmail account."""

        self.gmail = GmailEmailConnector(
            credentials_path=credentials_path,
            account_id=account_id,
            workspace_id=workspace_id,
        )

        self.credentials_path = (
            credentials_path
        )
        self.account_id = account_id
        self.workspace_id = workspace_id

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
    # ATTACHMENTS
    # ------------------------------------------------------------------

    @classmethod
    def validate_attachments(
        cls,
        attachments: Optional[List[Dict]],
    ) -> tuple[
        List[Dict],
        List[str],
    ]:
        """
        Validate campaign attachments.

        Each attachment is expected to contain:

            {
                "path": "/tmp/file.pdf",
                "filename": "file.pdf"
            }

        The filename is optional when the path already contains
        the correct filename.

        Returns:
            (valid_attachments, errors)
        """

        if not attachments:
            return [], []

        if not isinstance(
            attachments,
            list,
        ):
            return [], [
                "Attachments must be a list."
            ]

        valid = []
        errors = []
        total_size = 0

        for attachment in attachments:

            if not isinstance(
                attachment,
                dict,
            ):
                errors.append(
                    "Invalid attachment entry."
                )
                continue

            path = str(
                attachment.get(
                    "path",
                    "",
                )
                or ""
            ).strip()

            filename = str(
                attachment.get(
                    "filename",
                    "",
                )
                or ""
            ).strip()

            if not path:
                errors.append(
                    "Attachment path is missing."
                )
                continue

            if not os.path.isfile(path):
                errors.append(
                    f"Attachment not found: {path}"
                )
                continue

            if not filename:
                filename = os.path.basename(
                    path
                )

            extension = os.path.splitext(
                filename
            )[1].lower()

            if (
                extension
                not in cls.ALLOWED_ATTACHMENT_EXTENSIONS
            ):
                errors.append(
                    "Unsupported attachment type: "
                    f"{filename}"
                )
                continue

            try:
                size = os.path.getsize(
                    path
                )
            except OSError as exc:
                errors.append(
                    f"Could not read attachment "
                    f"{filename}: {exc}"
                )
                continue

            if size <= 0:
                errors.append(
                    f"Attachment is empty: {filename}"
                )
                continue

            if (
                size
                > cls.MAX_ATTACHMENT_SIZE
            ):
                errors.append(
                    f"Attachment is too large: "
                    f"{filename}"
                )
                continue

            if (
                total_size + size
                > cls.MAX_TOTAL_ATTACHMENT_SIZE
            ):
                errors.append(
                    "Total attachment size is too large. "
                    f"Maximum allowed is "
                    f"{cls.MAX_TOTAL_ATTACHMENT_SIZE // (1024 * 1024)} MB."
                )
                continue

            total_size += size

            valid.append(
                {
                    "path": path,
                    "filename": filename,
                    "size": size,
                    "mime_type": attachment.get(
                        "mime_type"
                    ),
                }
            )

        return valid, errors

    def _prepare_database_attachments(
        self,
        campaign_id: str,
    ) -> tuple[
        List[Dict],
        Optional[str],
        List[str],
    ]:
        """
        Load campaign attachments from the database and materialize
        them into temporary files.

        The database stores the attachment bytes as SQLite BLOBs.
        GmailEmailConnector expects file paths, so the files are
        temporarily recreated on disk for the duration of the
        campaign.

        Returns:
            (
                attachment_descriptors,
                temporary_directory,
                errors,
            )
        """

        try:

            rows = get_campaign_attachment_files(
                campaign_id
            )

        except Exception as exc:

            return (
                [],
                None,
                [
                    "Could not load campaign attachments "
                    f"from database: {exc}"
                ],
            )

        if not rows:
            return [], None, []

        temporary_directory = tempfile.mkdtemp(
            prefix=f"campaign_{campaign_id}_"
        )

        attachments = []
        errors = []

        total_size = 0

        for row in rows:

            attachment_id = row.get(
                "id"
            )

            filename = str(
                row.get(
                    "filename",
                    "",
                )
                or ""
            ).strip()

            mime_type = str(
                row.get(
                    "mime_type",
                    "",
                )
                or ""
            ).strip()

            file_data = row.get(
                "file_data"
            )

            if not filename:

                errors.append(
                    "Campaign attachment has no filename."
                )
                continue

            if not file_data:

                errors.append(
                    "Campaign attachment is empty: "
                    f"{filename}"
                )
                continue

            if isinstance(
                file_data,
                memoryview,
            ):
                file_data = file_data.tobytes()

            if not isinstance(
                file_data,
                bytes,
            ):

                errors.append(
                    "Campaign attachment data is invalid: "
                    f"{filename}"
                )
                continue

            size = len(file_data)

            if size <= 0:

                errors.append(
                    f"Campaign attachment is empty: {filename}"
                )
                continue

            if (
                size
                > self.MAX_ATTACHMENT_SIZE
            ):

                errors.append(
                    f"Attachment is too large: {filename}"
                )
                continue

            extension = os.path.splitext(
                filename
            )[1].lower()

            if (
                extension
                not in self.ALLOWED_ATTACHMENT_EXTENSIONS
            ):

                errors.append(
                    "Unsupported attachment type: "
                    f"{filename}"
                )
                continue

            if (
                total_size + size
                > self.MAX_TOTAL_ATTACHMENT_SIZE
            ):

                errors.append(
                    "Total attachment size is too large. "
                    f"Maximum allowed is "
                    f"{self.MAX_TOTAL_ATTACHMENT_SIZE // (1024 * 1024)} MB."
                )
                continue

            safe_filename = os.path.basename(
                filename
            )

            temporary_path = os.path.join(
                temporary_directory,
                safe_filename,
            )

            try:

                with open(
                    temporary_path,
                    "wb",
                ) as file_handle:

                    file_handle.write(
                        file_data
                    )

            except OSError as exc:

                errors.append(
                    "Could not materialize attachment "
                    f"{filename}: {exc}"
                )
                continue

            total_size += size

            attachments.append(
                {
                    "path": temporary_path,
                    "filename": safe_filename,
                    "size": size,
                    "mime_type": mime_type or None,
                    "attachment_id": attachment_id,
                }
            )

        if errors:

            try:
                shutil.rmtree(
                    temporary_directory,
                    ignore_errors=True,
                )
            except Exception:
                pass

            return (
                [],
                None,
                errors,
            )

        return (
            attachments,
            temporary_directory,
            [],
        )

    @staticmethod
    def _cleanup_attachment_directory(
        temporary_directory: Optional[str],
    ) -> None:
        """Remove temporary campaign attachment files."""

        if not temporary_directory:
            return

        try:

            shutil.rmtree(
                temporary_directory,
                ignore_errors=True,
            )

        except Exception as exc:

            print(
                "Could not clean temporary "
                f"attachment directory: {exc}"
            )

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
        attachments: Optional[List[Dict]] = None,
    ) -> tuple[
        bool,
        Optional[str],
    ]:
        """
        Send one campaign email through Gmail.

        Attachments are passed to GmailEmailConnector using:

            [
                {
                    "path": "/tmp/file.pdf",
                    "filename": "file.pdf",
                }
            ]
        """

        try:

            message_id = (
                self.gmail.send_email(
                    to_email=to_email,
                    subject=subject,
                    body=body,
                    sender_email=sender_email,
                    attachments=attachments or [],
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
        attachments: Optional[List[Dict]] = None,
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
                    attachments=attachments,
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
        personalization, retries, and persistent attachments.
        """

        campaign = get_campaign(
            campaign_id
        )

        if not campaign:

            return {
                "error": "Campaign not found"
            }

        if self.workspace_id is None or self.account_id is None:
            return {
                "error": "Campaign Gmail workspace context is required"
            }

        if campaign.get("workspace_id") != self.workspace_id:
            return {
                "error": "Campaign does not belong to the active workspace"
            }

        if campaign.get("account_id") != self.account_id:
            return {
                "error": "Campaign Gmail account does not match the active account"
            }

        account = get_gmail_account(
            self.account_id,
            self.workspace_id,
        )
        if not account or account.get("status") != "connected":
            return {
                "error": "Campaign Gmail account is not connected"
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

        # Temporary attachment directory.
        temporary_attachment_directory = None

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
            # VALIDATE RECIPIENTS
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

            # ----------------------------------------------------------
            # LOAD DATABASE ATTACHMENTS
            # ----------------------------------------------------------

            (
                database_attachments,
                temporary_attachment_directory,
                attachment_load_errors,
            ) = self._prepare_database_attachments(
                campaign_id
            )

            if attachment_load_errors:

                for error in attachment_load_errors:

                    add_campaign_log(
                        str(uuid.uuid4()),
                        campaign_id,
                        "attachment_error",
                        error,
                    )

                error_message = (
                    "Campaign attachments are invalid: "
                    + "; ".join(
                        attachment_load_errors
                    )
                )

                update_campaign_status(
                    campaign_id,
                    "failed",
                )

                add_campaign_log(
                    str(uuid.uuid4()),
                    campaign_id,
                    "error",
                    error_message,
                )

                return {
                    "error": error_message,
                    "sent": 0,
                    "failed": 0,
                    "skipped": 0,
                    "total": len(
                        recipients
                    ),
                    "failed_emails": [],
                }

            # ----------------------------------------------------------
            # VALIDATE MATERIALIZED ATTACHMENTS
            # ----------------------------------------------------------

            valid_attachments, attachment_errors = (
                self.validate_attachments(
                    database_attachments
                )
            )

            if attachment_errors:

                for error in attachment_errors:

                    add_campaign_log(
                        str(uuid.uuid4()),
                        campaign_id,
                        "attachment_error",
                        error,
                    )

                error_message = (
                    "Campaign attachments are invalid: "
                    + "; ".join(
                        attachment_errors
                    )
                )

                update_campaign_status(
                    campaign_id,
                    "failed",
                )

                add_campaign_log(
                    str(uuid.uuid4()),
                    campaign_id,
                    "error",
                    error_message,
                )

                return {
                    "error": error_message,
                    "sent": 0,
                    "failed": 0,
                    "skipped": 0,
                    "total": len(
                        recipients
                    ),
                    "failed_emails": [],
                }

            if valid_attachments:

                attachment_names = ", ".join(
                    attachment["filename"]
                    for attachment
                    in valid_attachments
                )

                add_campaign_log(
                    str(uuid.uuid4()),
                    campaign_id,
                    "attachments",
                    (
                        "Campaign attachments loaded: "
                        f"{attachment_names}"
                    ),
                )

                print(
                    "Campaign attachments loaded: "
                    f"{attachment_names}"
                )

            # ----------------------------------------------------------
            # STATS
            # ----------------------------------------------------------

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
                            attachments=valid_attachments,
                        )
                    )

                    if success:

                        if recipient_id:

                            update_recipient_status(
                                recipient_id,
                                "sent",
                            )

                        stats["sent"] += 1

                        attachment_text = ""

                        if valid_attachments:

                            attachment_text = (
                                " with "
                                f"{len(valid_attachments)} "
                                "attachment(s)"
                            )

                        add_campaign_log(
                            str(uuid.uuid4()),
                            campaign_id,
                            "sent",
                            (
                                f"Email sent to {email}"
                                f"{attachment_text} "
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

            final_status = (
                "failed"
                if stats["failed"] > 0 and stats["sent"] == 0
                else "completed"
            )

            update_campaign_status(
                campaign_id,
                final_status,
            )

            add_campaign_log(
                str(uuid.uuid4()),
                campaign_id,
                "complete" if final_status == "completed" else "failed",
                (
                    "Campaign completed: "
                    f"{stats['sent']} sent, "
                    f"{stats['failed']} failed, "
                    f"{stats['skipped']} skipped"
                ),
            )

            return stats

        except Exception as exc:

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

        finally:

            # ----------------------------------------------------------
            # CLEANUP TEMPORARY ATTACHMENTS
            # ----------------------------------------------------------

            self._cleanup_attachment_directory(
                temporary_attachment_directory
            )
