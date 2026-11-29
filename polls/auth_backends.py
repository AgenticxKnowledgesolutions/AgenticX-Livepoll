from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class EmailOrUsernameBackend(ModelBackend):
    """Log in with the e-mail address (case-insensitive). The username is accepted too, so older
    accounts keep working. Everything else (password check, inactive users, permissions) is Django's."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        if not username or password is None:
            return None
        username = username.strip()
        user = (User._default_manager.filter(username__iexact=username).first()
                or User._default_manager.filter(email__iexact=username).exclude(email="").first())
        if user is None:
            User().set_password(password)  # same timing for unknown users
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
