from .models import PRESENTATION_THEMES, THEME_INFO


def slide_themes(request):
    """The five slide themes, for the theme picker and gallery."""
    return {
        "slide_themes": [
            {"key": key, "label": label, **THEME_INFO[key]} for key, label in PRESENTATION_THEMES
        ]
    }


# Pages that are full-screen experiences (no workspace sidebar).
NO_SHELL_VIEWS = {"present", "audience", "home", "form_view", "form_editor", "form_responses_view", "public_form_view", "public_form_submit", "self_paced", "manage"}


def app_shell(request):
    """True when the page should show the workspace sidebar + hamburger (signed-in app pages)."""
    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else ""
    return {"show_shell": bool(request.user.is_authenticated and name not in NO_SHELL_VIEWS)}
