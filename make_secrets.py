"""Run on your own computer, then paste the values into the host's environment settings.
Never commit the output to Git or send it to anyone."""
import base64
import secrets

key = secrets.token_urlsafe(32)
totp = base64.b32encode(secrets.token_bytes(20)).decode()
print("CREATOR_ADMIN_KEY=" + key)
print("CREATOR_TOTP_SECRET=" + totp)
print("Google Authenticator: add an account manually, name 'Dad Naghshe', key = the TOTP secret above.")
