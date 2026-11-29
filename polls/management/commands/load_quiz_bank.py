import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from polls import services
from polls.models import Presentation, Slide

DEFAULT_FILE = Path(__file__).resolve().parents[2] / "data" / "ba532_quiz_bank.json"


class Command(BaseCommand):
    help = (
        "Import a quiz bank (JSON) as one self-paced quiz presentation per unit, plus a mixed "
        "'Grand Challenge' deck. Safe to run twice: decks that already exist are skipped."
    )

    def add_arguments(self, parser):
        parser.add_argument("owner", help="E-mail (login) of the presenter who will own the decks")
        parser.add_argument("--file", default=str(DEFAULT_FILE), help="Path to the JSON quiz bank")
        parser.add_argument("--per-quiz", type=int, default=10, help="Questions per person in a unit deck (default 10)")
        parser.add_argument("--grand", type=int, default=15, help="Questions per person in the Grand Challenge (default 15)")

    def handle(self, *args, owner, file, per_quiz, grand, **options):
        User = get_user_model()
        user = (User.objects.filter(username__iexact=owner).first()
                or User.objects.filter(email__iexact=owner).first())
        if user is None:
            raise CommandError(f"No account for '{owner}'. Create it first with create_presenter.")
        try:
            data = json.loads(Path(file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"Could not read the quiz bank: {exc}")

        course = data.get("course", "Quiz bank")
        units = data["units"]
        created = skipped = total_questions = 0
        with transaction.atomic():
            for unit in units:
                made = self._make(user, unit["title"], unit["questions"], per_quiz, unit.get("blurb", ""))
                total_questions += len(unit["questions"])
                created, skipped = (created + 1, skipped) if made else (created, skipped + 1)
            everything = [q for unit in units for q in unit["questions"]]
            made = self._make(user, f"{course} · Grand Challenge (all units)", everything, grand,
                              "Mixed questions from every unit.")
            created, skipped = (created + 1, skipped) if made else (created, skipped + 1)

        self.stdout.write(self.style.SUCCESS(
            f"{created} deck(s) created, {skipped} already existed. {total_questions} questions across {len(units)} units."))

    def _make(self, user, title, questions, limit, blurb):
        if Presentation.objects.filter(owner=user, title=title).exists():
            self.stdout.write(f"  skipped (already exists): {title}")
            return False
        presentation = Presentation.objects.create(
            owner=user, title=title[:200], self_paced=True, shuffle_options=True,
            question_limit=min(limit, len(questions)), form_description=blurb[:1000],
        )
        for q in questions:
            options = [(text[:200], index == q["answer"]) for index, text in enumerate(q["options"])]
            if sum(1 for _, correct in options if correct) != 1:
                raise CommandError(f"Question needs exactly one correct option: {q['q'][:60]}")
            services.create_slide(
                presentation, slide_type=Slide.QUIZ, question=q["q"][:300],
                options=options, explanation=q.get("why", ""),
            )
        self.stdout.write(f"  created: {title} ({len(questions)} questions, {presentation.question_limit} per person)")
        return True
