import secrets

print("CREATOR_ADMIN_KEY:")
print(secrets.token_urlsafe(48))

print("\nTOTP_SECRET:")
print(secrets.token_urlsafe(32))
