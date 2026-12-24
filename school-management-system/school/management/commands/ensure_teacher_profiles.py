"""
Ensure the local test/demo staff account has a real Teacher profile.

QA found that a `role=teacher` user without a Teacher row silently breaks
several teacher pages (My Class shows "Students: 0", My Pay shows UGX 0,
exam uploads and attendance history 400 with "Teacher profile not linked").

This command creates the missing Teacher profile (and minimal subjects so
marks entry works) for any teacher user that lacks one. Idempotent.

Run:  python manage.py ensure_teacher_profiles [--username teacher_local]
"""
from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model

from school.models import Teacher, Subject, ClassSubject, SchoolClass


DEFAULT_SUBJECTS = ["Mathematics", "English"]


class Command(BaseCommand):
    help = "Create Teacher profiles for teacher-role users that lack one, and attach default subjects."

    def add_arguments(self, parser):
        parser.add_argument('--username', default=None, help='Specific username to fix (default: all teacher-role users).')

    def handle(self, *args, **options):
        User = get_user_model()
        username = options.get('username')

        users = User.objects.filter(profile__role='teacher', is_active=True)
        if username:
            users = users.filter(username=username)

        fixed = 0
        for user in users:
            if Teacher.objects.filter(user=user).exists():
                self.stdout.write(f"Teacher profile already exists for {user.username}")
                continue
            # employee_id and phone are unique CharFields — give them unique
            # placeholder values so batch-fixing many teachers cannot collide.
            teacher = Teacher.objects.create(
                user=user,
                first_name=user.first_name or 'Teacher',
                last_name=user.last_name or user.username,
                phone=(getattr(getattr(user, 'profile', None), 'phone_number', None) or f"000-TEACH-{user.id:05d}"),
                employee_id=f"EMP-{user.id:05d}",
                is_class_teacher=False,
            )
            fixed += 1
            self.stdout.write(self.style.SUCCESS(f"Created Teacher profile for {user.username} (EMP-{user.id:05d})"))

        # Minimal subject catalogue so marks/assessment screens have something
        # to attach to (skip entirely if the school already has subjects).
        subjects_created = 0
        if not Subject.objects.exists():
            for name in DEFAULT_SUBJECTS:
                subj, created = Subject.objects.get_or_create(name=name)
                if created:
                    subjects_created += 1
                    self.stdout.write(self.style.SUCCESS(f"Created subject: {name}"))
            # Attach both subjects to every class that has none yet.
            for school_class in SchoolClass.objects.all():
                if not ClassSubject.objects.filter(school_class=school_class).exists():
                    for subj in Subject.objects.all():
                        ClassSubject.objects.create(
                            school_class=school_class,
                            subject=subj,
                            periods_per_week=5,
                        )
                    self.stdout.write(f"Attached subjects to class {school_class.level}")

        if fixed == 0 and subjects_created == 0:
            self.stdout.write("Nothing to do — all teacher users already have profiles.")
