import secrets
from django.conf import settings
from django.db import models


def generate_form_share_code():
    """Generates an 8-character unique alphanumeric share code for public forms."""
    alphabet = "23456789abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ"
    while True:
        code = "".join(secrets.choice(alphabet) for _ in range(8))
        if not Form.objects.filter(share_code=code).exists():
            return code


FORM_THEME_CHOICES = [
    ("classic_linen", "Classic Linen (AgenticX Brand)"),
    ("navy_professional", "Navy Professional (Corporate Slate)"),
    ("amber_minimal", "Amber Minimal (Warm Ivory)"),
    ("teal_modern", "Teal Modern (Fresh Mint)"),
    ("purple_creative", "Purple Creative (Royal Lavender)"),
]

QUESTION_TYPE_CHOICES = [
    ("short_answer", "Short Answer"),
    ("email", "Email"),
    ("phone", "Phone Number"),
    ("paragraph", "Paragraph"),
    ("multiple_choice", "Multiple Choice"),
    ("checkboxes", "Checkboxes"),
    ("dropdown", "Dropdown"),
    ("linear_scale", "Linear Scale"),
    ("mc_grid", "Multiple Choice Grid"),
    ("checkbox_grid", "Checkbox Grid"),
    ("date", "Date"),
    ("time", "Time"),
    ("file_upload", "File Upload"),
    # Form Content Elements
    ("section_header", "Title & Description Card"),
    ("image_card", "Image Block"),
    ("text_card", "Text Announcement"),
]


class FormFolder(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="form_folders",
    )
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        unique_together = [("owner", "name")]

    def __str__(self):
        return self.name


class Form(models.Model):
    STATUS_CHOICES = [
        ("draft", "Draft"),
        ("published", "Published"),
        ("archived", "Archived"),
    ]

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="custom_forms",
    )
    folder = models.ForeignKey(
        FormFolder,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="forms",
    )
    title = models.CharField(max_length=255, default="Untitled form")
    description = models.TextField(blank=True, default="")
    share_code = models.CharField(
        max_length=16,
        unique=True,
        default=generate_form_share_code,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="published",
        db_index=True,
    )

    # Quiz Mode
    is_quiz = models.BooleanField(default=False)
    total_points = models.PositiveIntegerField(default=0)
    release_scores_immediately = models.BooleanField(default=True)
    show_correct_answers = models.BooleanField(default=True)
    show_point_values = models.BooleanField(default=True)
    show_question_feedback = models.BooleanField(default=True)

    # Response & Availability Settings
    collect_emails = models.BooleanField(default=False)
    allow_anonymous = models.BooleanField(default=True)
    limit_one_response = models.BooleanField(default=False)
    allow_response_editing = models.BooleanField(default=False)
    max_responses = models.PositiveIntegerField(default=0)  # 0 = unlimited
    accepting_responses = models.BooleanField(default=True)
    close_date = models.DateTimeField(null=True, blank=True)
    closed_message = models.TextField(
        blank=True,
        default="This form is no longer accepting responses.",
    )

    # Presentation Settings
    show_progress_bar = models.BooleanField(default=True)
    shuffle_questions = models.BooleanField(default=False)
    confirmation_message = models.TextField(
        default="Your response has been recorded.",
    )
    allow_view_summary = models.BooleanField(default=False)
    show_submit_another = models.BooleanField(default=False)

    # Form Theme Customization (Scoped to the form only)
    theme_preset = models.CharField(
        max_length=30,
        choices=FORM_THEME_CHOICES,
        default="classic_linen",
    )
    header_color = models.CharField(max_length=30, default="#14213D")
    bg_color = models.CharField(max_length=30, default="#F1ECEE")
    font_style = models.CharField(max_length=30, default="sans")
    header_image_url = models.CharField(max_length=500, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.title

    @property
    def response_count(self):
        return self.responses.filter(is_complete=True).count()

    @property
    def is_accepting(self):
        if not self.accepting_responses:
            return False
        if self.status != "published":
            return False
        if self.max_responses > 0 and self.response_count >= self.max_responses:
            return False
        if self.close_date:
            from django.utils import timezone
            if timezone.now() > self.close_date:
                return False
        return True


class FormSection(models.Model):
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name="sections")
    title = models.CharField(max_length=255, blank=True, default="Section")
    description = models.TextField(blank=True, default="")
    order = models.PositiveIntegerField(default=0)
    after_section_action = models.CharField(
        max_length=30,
        default="next",
        choices=[("next", "Continue to next section"), ("submit", "Submit form"), ("goto", "Go to section")],
    )
    goto_section = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="targeted_by_sections",
    )

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"{self.form.title} - {self.title or f'Section {self.order + 1}'}"


class FormQuestion(models.Model):
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name="questions")
    section = models.ForeignKey(
        FormSection,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="questions",
    )
    question_type = models.CharField(max_length=30, choices=QUESTION_TYPE_CHOICES, default="multiple_choice")
    title = models.TextField(blank=True, default="Untitled Question")
    description = models.TextField(blank=True, default="")
    image_url = models.CharField(max_length=500, blank=True, default="")
    required = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)

    # Restrictions & Validation
    min_length = models.PositiveIntegerField(null=True, blank=True)
    max_length = models.PositiveIntegerField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.form_id and self.section_id:
            self.form = self.section.form
        super().save(*args, **kwargs)

    @property
    def is_required(self):
        return self.required

    @is_required.setter
    def is_required(self, val):
        self.required = bool(val)
    min_selections = models.PositiveIntegerField(null=True, blank=True)
    max_selections = models.PositiveIntegerField(null=True, blank=True)
    validation_type = models.CharField(max_length=30, blank=True, default="")  # number, text, email, url, regex
    validation_value = models.CharField(max_length=255, blank=True, default="")
    custom_error_message = models.CharField(max_length=255, blank=True, default="")

    # Scale settings
    scale_min = models.PositiveIntegerField(default=1)
    scale_max = models.PositiveIntegerField(default=5)
    scale_min_label = models.CharField(max_length=100, blank=True, default="")
    scale_max_label = models.CharField(max_length=100, blank=True, default="")

    # File upload settings
    allowed_file_types = models.CharField(max_length=150, default="pdf,png,jpg,jpeg,doc,docx")
    max_file_size_mb = models.PositiveIntegerField(default=10)
    max_file_count = models.PositiveIntegerField(default=1)

    # Other Option
    has_other_option = models.BooleanField(default=False)
    shuffle_options = models.BooleanField(default=False)

    # Quiz mode options
    points = models.PositiveIntegerField(default=0)
    correct_feedback = models.TextField(blank=True, default="")
    incorrect_feedback = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return f"[{self.get_question_type_display()}] {self.title[:50]}"


class FormOption(models.Model):
    question = models.ForeignKey(FormQuestion, on_delete=models.CASCADE, related_name="options")
    text = models.CharField(max_length=255)
    image_url = models.CharField(max_length=500, blank=True, default="")
    order = models.PositiveIntegerField(default=0)
    is_correct = models.BooleanField(default=False)
    go_to_section = models.ForeignKey(
        FormSection,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="branching_options",
    )

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.text


class FormGridRow(models.Model):
    question = models.ForeignKey(FormQuestion, on_delete=models.CASCADE, related_name="grid_rows")
    text = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.text


class FormGridColumn(models.Model):
    question = models.ForeignKey(FormQuestion, on_delete=models.CASCADE, related_name="grid_columns")
    text = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        return self.text


class FormResponse(models.Model):
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name="responses")
    respondent_id = models.CharField(max_length=64, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="form_submissions",
    )
    respondent_email = models.CharField(max_length=254, blank=True, default="")
    score = models.FloatField(default=0.0)
    total_possible_score = models.FloatField(default=0.0)
    percentage = models.FloatField(default=0.0)
    completion_seconds = models.PositiveIntegerField(default=0)
    ip_hash = models.CharField(max_length=64, blank=True, default="")
    submitted_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    edit_token = models.CharField(max_length=40, blank=True, default="", db_index=True)
    is_complete = models.BooleanField(default=True)
    # Set only when the form allows one response per person. The unique constraint below makes the
    # database refuse a second response even if two requests arrive at the same moment.
    unique_key = models.CharField(max_length=80, null=True, blank=True, default=None, editable=False)

    class Meta:
        ordering = ["-submitted_at"]
        constraints = [
            models.UniqueConstraint(fields=["form", "unique_key"], name="one_response_per_respondent"),
        ]

    def __str__(self):
        return f"Response #{self.id} on {self.form.title} by {self.respondent_email or self.respondent_id[:8]}"


class QuestionResponse(models.Model):
    response = models.ForeignKey(FormResponse, on_delete=models.CASCADE, related_name="answers")
    question = models.ForeignKey(FormQuestion, on_delete=models.CASCADE, related_name="answers")
    text_value = models.TextField(blank=True, default="")
    selected_options = models.ManyToManyField(FormOption, blank=True, related_name="option_responses")
    other_text = models.CharField(max_length=255, blank=True, default="")
    scale_value = models.PositiveIntegerField(null=True, blank=True)
    grid_data = models.JSONField(blank=True, default=dict)  # {"row_id": ["col_id", ...]}
    file = models.FileField(upload_to="form_uploads/%Y/%m/", null=True, blank=True)
    points_awarded = models.FloatField(default=0.0)
    is_correct = models.BooleanField(null=True, blank=True)
    graded_manually = models.BooleanField(default=False)

    @property
    def answer_text(self):
        return self.text_value

    @answer_text.setter
    def answer_text(self, val):
        self.text_value = val

    @property
    def selected_option(self):
        return self.selected_options.first()

    def __str__(self):
        return f"Answer for Q{self.question_id} on Response #{self.response_id}"


class ExportFile(models.Model):
    form = models.ForeignKey(Form, on_delete=models.CASCADE, related_name="export_files")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="form_exports",
    )
    filename = models.CharField(max_length=255)
    file_path = models.CharField(max_length=500)
    file_size = models.PositiveIntegerField(default=0)
    row_count = models.PositiveIntegerField(default=0)
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)
    section = models.ForeignKey(
        FormSection,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="export_files",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.filename} ({self.form.title})"
