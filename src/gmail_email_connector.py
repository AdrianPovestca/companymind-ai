"""Gmail API connector for sending and receiving emails."""
import os
import json
import base64
from email.mime.text import MIMEText
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials as UserCredentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.api_core.exceptions import GoogleAPICallError
from googleapiclient.discovery import build


class GmailEmailConnector:
    """Connector for Gmail API - handles sending and receiving emails."""
    
    SCOPES = ['https://www.googleapis.com/auth/gmail.modify']
    
    def __init__(self, credentials_path: str = None):
        """Initialize Gmail connector - lazy load service on first use."""
        if os.getenv('GMAIL_CREDENTIALS_JSON'):
            self.credentials_path = '/tmp/gmail_oauth_credentials.json'
            with open(self.credentials_path, 'w') as f:
                f.write(os.getenv('GMAIL_CREDENTIALS_JSON'))
        else:
            self.credentials_path = credentials_path or os.getenv(
                'GMAIL_CREDENTIALS_PATH',
                'gmail_oauth_credentials.json'
            )
        
        if os.getenv('GMAIL_TOKEN_JSON'):
            self.token_path = '/tmp/gmail_token.json'
            with open(self.token_path, 'w') as f:
                f.write(os.getenv('GMAIL_TOKEN_JSON'))
        else:
            self.token_path = os.getenv(
                'GMAIL_TOKEN_PATH',
                os.path.dirname(self.credentials_path) + '/token.json'
            )
        
        self._service = None
    
    @property
    def service(self):
        """Lazy load service on first use - prevents blocking at startup."""
        if self._service is None:
            self._authenticate()
        return self._service
    
    def _authenticate(self):
        """Authenticate with Gmail API using OAuth."""
        if not os.path.exists(self.credentials_path):
            raise FileNotFoundError(
                f"Credentials file not found: {self.credentials_path}"
            )
        
        creds = None
        
        if os.path.exists(self.token_path):
            try:
                creds = UserCredentials.from_authorized_user_file(
                    self.token_path,
                    self.SCOPES
                )
            except Exception as e:
                print(f"Token load error: {e}")
                creds = None
        
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    self.credentials_path,
                    self.SCOPES
                )
                creds = flow.run_local_server(
                    port=0,
                    open_browser=False
                )
                
                token_dir = os.path.dirname(self.token_path)
                if token_dir:
                    os.makedirs(token_dir, exist_ok=True)
                
                with open(self.token_path, 'w') as token:
                    token.write(creds.to_json())
        
        self._service = build(
            'gmail',
            'v1',
            credentials=creds
        )
    
    def send_reply(
        self,
        message_id: str,
        reply_text: str,
        subject: str = None
    ) -> str:
        """Send a reply to an email."""
        try:
            message = self.service.users().messages().get(
                userId='me',
                id=message_id
            ).execute()
            
            headers = message['payload']['headers']
            
            from_email = next(
                (
                    h['value']
                    for h in headers
                    if h['name'] == 'From'
                ),
                None
            )
            
            original_subject = next(
                (
                    h['value']
                    for h in headers
                    if h['name'] == 'Subject'
                ),
                ''
            )
            
            reply_subject = subject or f"Re: {original_subject}"
            
            if not reply_subject.startswith('Re:'):
                reply_subject = f"Re: {reply_subject}"
            
            msg = MIMEText(reply_text)
            msg['to'] = from_email
            msg['subject'] = reply_subject
            msg['in-reply-to'] = message_id
            msg['references'] = message_id
            
            raw = base64.urlsafe_b64encode(
                msg.as_bytes()
            ).decode()
            
            sent_message = self.service.users().messages().send(
                userId='me',
                body={'raw': raw}
            ).execute()
            
            return sent_message.get('id')
            
        except Exception as e:
            print(f"Error sending reply: {e}")
            return None
    
    def send_email(
        self,
        to_email: str,
        subject: str,
        body: str,
        sender_email: str = None
    ) -> str:
        """Send an email."""
        try:
            msg = MIMEText(body)
            msg['to'] = to_email
            msg['subject'] = subject
            
            if sender_email:
                msg['from'] = sender_email
            
            raw = base64.urlsafe_b64encode(
                msg.as_bytes()
            ).decode()
            
            sent_message = self.service.users().messages().send(
                userId='me',
                body={'raw': raw}
            ).execute()
            
            return sent_message.get('id')
            
        except Exception as e:
            print(f"Error sending email: {e}")
            return None
    
    def get_emails(
        self,
        query: str = None,
        max_results: int = 10
    ) -> list:
        """Fetch emails from Gmail."""
        try:
            results = self.service.users().messages().list(
                userId='me',
                q=query or '',
                maxResults=max_results
            ).execute()
            
            messages = results.get('messages', [])
            emails = []
            
            for msg in messages:
                email_data = self.service.users().messages().get(
                    userId='me',
                    id=msg['id'],
                    format='full'
                ).execute()
                
                emails.append(email_data)
            
            return emails
            
        except Exception as e:
            print(f"Error fetching emails: {e}")
            return []
