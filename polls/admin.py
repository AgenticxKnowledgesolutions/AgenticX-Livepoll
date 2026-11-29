from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import User

from .models import Option, Participant, Presentation, Response, Slide


class OptionInline(admin.TabularInline):
    model = Option
    extra = 0


@admin.register(Slide)
class SlideAdmin(admin.ModelAdmin):
    list_display = ("question", "type", "presentation", "order", "voting_open")
    inlines = [OptionInline]


admin.site.register(Presentation)
admin.site.register(Participant)
admin.site.register(Response)


admin.site.unregister(User)


@admin.register(User)
class PresenterAdmin(DjangoUserAdmin):
    """Accounts are created here only (there is no public sign-up). Use the e-mail address as the username."""

    list_display = ("username", "first_name", "email", "is_active", "is_staff", "last_login")
    add_fieldsets = (
        (None, {
            "classes": ("wide",),
            "description": "Use the person's e-mail address as the username. They log in with that e-mail. "
                           "Leave 'Staff status' off for normal presenters.",
            "fields": ("username", "email", "first_name", "password1", "password2", "is_staff"),
        }),
    )
