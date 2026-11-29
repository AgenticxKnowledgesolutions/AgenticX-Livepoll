from django import forms
from django.contrib.auth.forms import AuthenticationForm

from .models import DEFAULT_THEME, PRESENTATION_THEMES, Presentation, Slide, normalize_theme


class PresentationForm(forms.ModelForm):
    # Plain field: an unknown value falls back to the default design instead of rejecting the form.
    theme = forms.CharField(required=False, max_length=30)

    class Meta:
        model = Presentation
        fields = ["title", "theme"]
        labels = {"title": "Presentation title"}
        help_texts = {"title": "Choose a name your audience will recognize."}
        widgets = {"title": forms.TextInput(attrs={"placeholder": "e.g. Team feedback workshop"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["theme"].initial = DEFAULT_THEME

    def clean_theme(self):
        return normalize_theme(self.cleaned_data.get("theme") or DEFAULT_THEME)


class PresentationSettingsForm(forms.ModelForm):
    brand_color = forms.CharField(
        required=False, max_length=7, label="Brand colour",
        widget=forms.TextInput(attrs={"type": "color"}),
        help_text="Recolours the slide area (charts and accents). Leave unchanged to use the theme colours.",
    )
    clear_brand = forms.BooleanField(required=False, label="Use theme colours (remove brand colour)")
    remove_logo = forms.BooleanField(required=False, label="Remove logo")
    remove_background = forms.BooleanField(required=False, label="Remove background picture")

    class Meta:
        model = Presentation
        fields = ["title", "theme", "max_per_ip", "self_paced", "shuffle_options", "question_limit", "rtl", "brand_logo", "brand_color", "background_image"]
        labels = {
            "max_per_ip": "Max people per network address (0 = no limit)",
            "self_paced": "Self-paced mode (people answer on their own, no presenter needed)",
            "rtl": "Right-to-left language (Arabic, Hebrew, Urdu...)",
            "brand_logo": "Logo (shown on the slide)",
            "background_image": "Background picture (behind the slide text)",
            "shuffle_options": "Shuffle the answer options (self-paced)",
            "question_limit": "Questions per person (self-paced, 0 = all)",
        }
        help_texts = {
            "max_per_ip": "Anti-abuse option. Keep 0 if everyone is on the same Wi-Fi (e.g. a classroom).",
            "question_limit": "Each person gets this many randomly chosen questions, in random order. Good for practice banks.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["theme"].choices = PRESENTATION_THEMES
        self.fields["question_limit"].required = False
        self.fields["question_limit"].widget.attrs.update({"min": 0, "max": 200})
        if self.instance and self.instance.pk:
            self.initial["theme"] = normalize_theme(self.instance.theme)
            self.initial["brand_color"] = self.instance.brand_color or "#14213D"

    def clean_question_limit(self):
        return min(self.cleaned_data.get("question_limit") or 0, 200)

    def clean_brand_color(self):
        import re
        value = (self.cleaned_data.get("brand_color") or "").strip()
        if value and not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise forms.ValidationError("Use a colour like #14213D.")
        return value.upper()

    def clean_brand_logo(self):
        from django.conf import settings

        logo = self.cleaned_data.get("brand_logo")
        if logo and hasattr(logo, "size"):
            if logo.size > settings.MAX_IMAGE_MB * 1024 * 1024:
                raise forms.ValidationError(f"Logo is too large (max {settings.MAX_IMAGE_MB} MB).")
        return logo

    def clean_background_image(self):
        from django.conf import settings

        pic = self.cleaned_data.get("background_image")
        if pic and hasattr(pic, "size") and pic.size > settings.MAX_IMAGE_MB * 1024 * 1024:
            raise forms.ValidationError(f"Picture is too large (max {settings.MAX_IMAGE_MB} MB).")
        return pic

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("clear_brand"):
            obj.brand_color = ""
        if self.cleaned_data.get("remove_logo"):
            obj.brand_logo = None
        if self.cleaned_data.get("remove_background"):
            obj.background_image = None
        if commit:
            obj.save()
        return obj


class SlideForm(forms.Form):
    type = forms.ChoiceField(
        choices=list(Slide.TYPE_CHOICES) + [("Form fields (self-paced forms)", Slide.FORM_TYPE_CHOICES)],
        label="Question type",
    )
    required = forms.BooleanField(required=False, label="Required (forms only)")
    question = forms.CharField(
        max_length=300,
        widget=forms.TextInput(attrs={"placeholder": "Ask your audience a question"}),
    )
    options = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 5, "placeholder": "One option per line"}),
        help_text="2 to 10 options, one per line. For a quiz, put * in front of the correct one.",
    )
    scale_min = forms.IntegerField(required=False, min_value=0, max_value=9, initial=1, label="From")
    scale_max = forms.IntegerField(required=False, min_value=1, max_value=10, initial=5, label="To")
    scale_min_label = forms.CharField(required=False, max_length=60, label="Low label",
                                      widget=forms.TextInput(attrs={"placeholder": "e.g. Not at all"}))
    scale_max_label = forms.CharField(required=False, max_length=60, label="High label",
                                      widget=forms.TextInput(attrs={"placeholder": "e.g. Very much"}))
    notes = forms.CharField(
        required=False, max_length=2000, label="Presenter notes (private)",
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "Only you see these, on the presenter screen and the phone remote."}),
    )
    explanation = forms.CharField(
        required=False, max_length=1000, label="Explanation (quiz)",
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Shown with the correct answer after voting closes."}),
    )
    image = forms.ImageField(required=False, label="Upload Image")
    image_url = forms.URLField(required=False, max_length=500, label="Or Image URL",
                               widget=forms.URLInput(attrs={"placeholder": "https://example.com/image.jpg"}))

    def clean_image(self):
        from django.conf import settings

        image = self.cleaned_data.get("image")
        if image and image.size > settings.MAX_IMAGE_MB * 1024 * 1024:
            raise forms.ValidationError(f"Image is too large (max {settings.MAX_IMAGE_MB} MB).")
        return image

    def clean(self):
        data = super().clean()
        slide_type = data.get("type")
        data["parsed_options"] = []

        if slide_type in (Slide.POLL, Slide.QUIZ, Slide.RANKING, Slide.TRUEFALSE, Slide.CONTENT,
                          Slide.DROPDOWN, Slide.CHECKBOXES, Slide.POINTS100):
            parsed = []
            raw_options = []
            if hasattr(self.data, "getlist"):
                raw_options = [t.strip() for t in self.data.getlist("option_text") if t.strip()]
            if not raw_options:
                val = self.data.get("option_text")
                if isinstance(val, (list, tuple)):
                    raw_options = [str(t).strip() for t in val if str(t).strip()]

            if raw_options:
                correct_idx = str(self.data.get("quiz_correct", "0")).strip()
                for i, text in enumerate(raw_options):
                    is_corr = (str(i) == correct_idx) and (slide_type == Slide.QUIZ)
                    parsed.append((text[:200], is_corr))
            else:
                for line in (data.get("options") or "").splitlines():
                    line = line.strip()
                    correct = line.startswith("*")
                    text = line.lstrip("*").strip()
                    if text:
                        parsed.append((text[:200], correct and slide_type == Slide.QUIZ))

            if slide_type == Slide.TRUEFALSE and not parsed:
                parsed = [("True", False), ("False", False)]

            if slide_type in (Slide.POLL, Slide.QUIZ):
                if not 2 <= len(parsed) <= 10:
                    self.add_error("options", "Please enter between 2 and 10 options.")
                elif slide_type == Slide.QUIZ and sum(1 for _, c in parsed if c) != 1:
                    self.add_error("options", "Mark exactly one option as correct.")
            elif slide_type in (Slide.DROPDOWN, Slide.CHECKBOXES):
                if not 2 <= len(parsed) <= 20:
                    self.add_error("options", "Please enter between 2 and 20 options.")
            elif slide_type == Slide.POINTS100:
                if not 2 <= len(parsed) <= 8:
                    self.add_error("options", "100-points questions need between 2 and 8 options.")
            elif slide_type == Slide.RANKING:
                if not 2 <= len(parsed) <= 6:
                    self.add_error("options", "Ranking questions require between 2 and 6 items to prioritize.")
            elif slide_type == Slide.TRUEFALSE:
                if len(parsed) != 2:
                    self.add_error("options", "True/False questions must have exactly 2 options (True and False).")

            data["parsed_options"] = parsed

        elif slide_type == Slide.SCALE:
            low = data.get("scale_min")
            high = data.get("scale_max")
            data["scale_min"] = 1 if low is None else low
            data["scale_max"] = 5 if high is None else high
            if data["scale_max"] <= data["scale_min"]:
                self.add_error("scale_max", "The top of the scale must be higher than the bottom.")
            elif data["scale_max"] - data["scale_min"] > 10:
                self.add_error("scale_max", "A scale can have at most 11 values (for example 0 to 10).")

        elif slide_type == Slide.PIN:
            # Pin on image requires an image
            if not data.get("image") and not data.get("image_url"):
                self.add_error("image", "Pin on Image questions require an image file or image URL.")
        return data


class LoginForm(AuthenticationForm):
    """E-mail + password. The field is still called "username" so Django's machinery keeps working."""

    username = forms.CharField(
        label="Email",
        max_length=254,
        widget=forms.TextInput(attrs={
            "id": "login-email", "autocomplete": "username", "inputmode": "email",
            "autocapitalize": "none", "spellcheck": "false", "placeholder": "you@company.com",
        }),
    )
    password = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={
            "id": "login-password", "autocomplete": "current-password", "placeholder": "Your password",
        }),
    )
    error_messages = {
        "invalid_login": "That email and password do not match. Please try again.",
        "inactive": "This account is turned off. Please contact your administrator.",
    }
