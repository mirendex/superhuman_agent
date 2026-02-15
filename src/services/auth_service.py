from src.infrastructure.google_auth import GoogleAuthService


class AuthService:
    """Authorization service that isolates OAuth provider from handlers."""

    def needs_authorization(self) -> bool:
        return GoogleAuthService.needs_authorization()

    def has_pending_auth(self) -> bool:
        return GoogleAuthService.has_pending_auth()

    def generate_auth_url(self) -> str | None:
        return GoogleAuthService.generate_auth_url()

    def exchange_auth_code(self, auth_code: str) -> bool:
        return GoogleAuthService.exchange_auth_code(auth_code)

    def invalidate_credentials(self) -> None:
        GoogleAuthService.invalidate_credentials()

    def reset_google_connection(self) -> None:
        GoogleAuthService.reset_auth()
