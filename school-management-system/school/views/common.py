# pyright: reportAttributeAccessIssue=false, reportIncompatibleMethodOverride=false, reportArgumentType=false, reportOptionalMemberAccess=false, reportCallIssue=false
from typing import Any, Dict, Optional, cast
from rest_framework import viewsets, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError as DRFValidationError
from django.contrib.auth import authenticate, login, logout
from django.db.models import Avg, Q, Count, Sum, Max # Added for aggregation
from django.db import transaction, IntegrityError, OperationalError # Added for atomic operations and DB error handling
from datetime import date, timedelta, datetime # Added for date and time operations
from django.utils import timezone # Added for timezone awareness
from school.models import (
    ChatMessage,
    SchoolClass, Subject, ClassSubject, DocumentDraft, Teacher, Student, FeeStructure, Mark, Attendance, Timetable, UserProfile, 
    AcademicTerm, PromotionAudit, AlumniRegister, OTP, IDCounter, GradingScale, UserSession, SecurityAuditLog, 
    APICredential, APICredentialHealthLog, Payment, Invoice, ClassCharge, Event, SystemSetting, TeacherAttendance, TeacherAttendanceQRToken, 
    Notification, Announcement, ExamPaper, InvoiceAdjustment, StudentGuardianLink, PrintQueueItem,
    DepositBatch, ExpenseCategory, Expense, CashbookClose, InstallmentPlan, InstallmentPlanItem,
    FeePromise, FeeReminderLog, ResultsHoldLog, CommunicationCampaign, CommunicationDelivery,  # Added new models
    ExamType, AcademicCalendarEvent, TermInstallmentPlan, StudentDebtRecord, TeacherSalary, TeacherAllowance,
    OtherStaff, StaffPayroll
) 
from school.serializers import (
    ChatMessageSerializer,
    SchoolClassSerializer, SubjectSerializer, ClassSubjectSerializer, DocumentDraftSerializer, TeacherSerializer, StudentSerializer, 
    FeeStructureSerializer, MarkSerializer, AttendanceSerializer, 
    TimetableSerializer, UserSerializer, AcademicTermSerializer, 
    PromotionAuditSerializer, # Added new serializers 
    GradingScaleSerializer, UserSessionSerializer, SecurityAuditLogSerializer, 
    APICredentialSerializer, APICredentialHealthLogSerializer, PaymentSerializer, InvoiceSerializer, EventSerializer, SystemSettingSerializer, 
    TeacherAttendanceSerializer, 
    NotificationSerializer, AnnouncementSerializer, ExamPaperSerializer, ClassChargeSerializer, PrintQueueItemSerializer,
    InvoiceAdjustmentSerializer, StudentGuardianLinkSerializer, 
    DepositBatchSerializer, ExpenseCategorySerializer, ExpenseSerializer, CashbookCloseSerializer,
    InstallmentPlanSerializer, FeePromiseSerializer,
    FeeReminderLogSerializer, CommunicationCampaignSerializer,
    CommunicationDeliverySerializer,
    ExamTypeSerializer, AcademicCalendarEventSerializer, TermInstallmentPlanSerializer, StudentDebtRecordSerializer,
    TeacherSalarySerializer, TeacherAllowanceSerializer, OtherStaffSerializer, StaffPayrollSerializer
) 
from school.utils import (
    generate_graduation_certificate_pdf, send_sms, generate_random_password, generate_otp,
    send_email, generate_teacher_credential_pdf, generate_teacher_appointment_letter_pdf, generate_student_registration_pdf, generate_staff_credential_pdf, generate_parent_credential_pdf,
    generate_family_credential_pdf,
    generate_student_credential_pdf, generate_admission_letter_pdf,
    generate_report_card_pdf, generate_payment_receipt_pdf, generate_fee_statement_pdf,
    generate_mail_merge_letter_pdf,
    _safe_format_template,
    sanitize_rich_text_html, rich_text_to_plain_text, get_active_api_credential,
    invoice_status_for,
    generate_deposit_batch_report_pdf, generate_cashbook_close_pdf, generate_cashier_handover_pdf,  # Added new utility functions
)
from django.shortcuts import render
from django.http import HttpResponse
from django.conf import settings
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.csrf import csrf_protect
from django.middleware.csrf import get_token
from django.utils.dateparse import parse_datetime
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from school.validators import validate_phone_number
from django.http import FileResponse
import secrets
from django.utils.decorators import method_decorator
from django.contrib.auth.models import User
from django.template.loader import render_to_string
from django.core.cache import cache
from django.contrib.sessions.models import Session
from django.core.files.storage import default_storage
from django.core.files.base import ContentFile
import requests
from decimal import Decimal, ROUND_HALF_UP
import logging
import json
import re
import base64
import io
import zipfile
import qrcode
import uuid
from PIL import Image, UnidentifiedImageError


# ============ shared helpers / constants (moved verbatim from views.py) ============

logger = logging.getLogger(__name__)


def _truthy(v):
    return str(v or '').strip().lower() in ('1', 'true', 'yes', 'y', 'on')


def _current_term():
    return AcademicTerm.objects.filter(is_archived=False).order_by('-academic_year', '-term_number', '-start_date').first()


def _exact_term_for_date(target_date):
    if not target_date:
        return None
    return AcademicTerm.objects.filter(start_date__lte=target_date, end_date__gte=target_date).order_by('-academic_year', '-term_number', '-start_date').first()


def _term_for_date(target_date):
    if not target_date:
        return _current_term()
    return _exact_term_for_date(target_date) or _current_term()


def _term_covers_range(term, start_date, end_date=None, *, allow_holiday_break=False):
    if not term or not start_date:
        return False
    end_v = end_date or start_date
    window_end = term.end_date + timedelta(days=max(0, int(term.holiday_break_days or 0))) if allow_holiday_break else term.end_date
    return term.start_date <= start_date <= window_end and term.start_date <= end_v <= window_end


def _find_term_covering_range(start_date, end_date=None, *, allow_holiday_break=False, include_archived=False):
    qs = AcademicTerm.objects.all()
    if not include_archived:
        qs = qs.filter(is_archived=False)
    for term in qs.order_by('-academic_year', '-term_number', '-start_date'):
        if _term_covers_range(term, start_date, end_date, allow_holiday_break=allow_holiday_break):
            return term
    return None


def _require_term_window(*, start_date, end_date=None, allow_holiday_break=False, include_archived=False, label='date'):
    term = _find_term_covering_range(start_date, end_date, allow_holiday_break=allow_holiday_break, include_archived=include_archived)
    if term:
        return term
    end_v = end_date or start_date
    if end_date and end_date != start_date:
        raise DRFValidationError({label: f'{label} must fall within a configured academic term window.'})
    raise DRFValidationError({label: f'{label} must fall within a configured academic term.'})


def _require_active_term_target(academic_year, term_number, *, label='term'):
    active_term = _current_term()
    if not active_term:
        raise DRFValidationError({label: 'No active term is configured.'})
    if int(academic_year) != int(active_term.academic_year) or int(term_number) != int(active_term.term_number):
        raise DRFValidationError({label: f'Only the active term ({active_term.term_number}/{active_term.academic_year}) can be used right now.'})
    return active_term


def _term_sort_key(year, term):
    try:
        return (int(year), int(term))
    except Exception:
        return None


def _iter_student_term_pairs_upto(student, academic_year, term_number):
    target = _term_sort_key(academic_year, term_number)
    if target is None or not student:
        return []
    pairs = set()
    for inv in Invoice.objects.filter(student=student).values_list('academic_year', 'term_number'):
        key = _term_sort_key(inv[0], inv[1])
        if key and key <= target:
            pairs.add(key)
    for pay in Payment.objects.filter(student=student).values_list('academic_year', 'term_number'):
        key = _term_sort_key(pay[0], pay[1])
        if key and key <= target:
            pairs.add(key)
    for adj in InvoiceAdjustment.objects.filter(student=student, is_active=True).values_list('academic_year', 'term_number'):
        key = _term_sort_key(adj[0], adj[1])
        if key and key <= target:
            pairs.add(key)
    if target not in pairs:
        pairs.add(target)
    return sorted(pairs)


def _base_due_for_term(student, academic_year, term_number):
    if not student or not student.current_class_id:
        return Decimal('0.00')
    inv = Invoice.objects.filter(student=student, academic_year=academic_year, term_number=term_number).first()
    if inv is not None and inv.amount_due is not None:
        try:
            return Decimal(str(inv.amount_due)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except Exception:
            pass
    fs = FeeStructure.objects.filter(school_class_id=student.current_class_id, year=academic_year, term=term_number).first()
    if fs:
        try:
            return Decimal(str(fs.amount)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        except Exception:
            return Decimal('0.00')
    try:
        return (Decimal(str(student.current_class.annual_fee)) / Decimal('3')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


def _class_extras_for_term(student, academic_year, term_number):
    if not student or not student.current_class_id:
        return Decimal('0.00')
    sec = (student.section or '').strip().upper()
    cq = ClassCharge.objects.filter(
        school_class_id=student.current_class_id,
        is_active=True,
        is_published=True,
    ).filter(Q(section__isnull=True) | Q(section='') | Q(section=sec)).filter(
        Q(academic_year__isnull=True) | Q(academic_year=academic_year)
    ).filter(
        Q(term_number__isnull=True) | Q(term_number=term_number)
    )
    v = cq.aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    try:
        return Decimal(str(v)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


def _adjustments_for_term(student, academic_year, term_number):
    if not student:
        return Decimal('0.00')
    v = InvoiceAdjustment.objects.filter(
        student=student,
        academic_year=academic_year,
        term_number=term_number,
        is_active=True,
    ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    try:
        return Decimal(str(v)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


def _payments_for_term(student, academic_year, term_number):
    if not student:
        return Decimal('0.00')
    v = Payment.objects.filter(
        student=student,
        academic_year=academic_year,
        term_number=term_number,
        status__in=['received', 'approved'],
    ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    try:
        return Decimal(str(v)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal('0.00')


def _opening_balance_before_term(student, academic_year, term_number):
    opening = Decimal('0.00')
    target = _term_sort_key(academic_year, term_number)
    if target is None:
        return opening
    for yr, tm in _iter_student_term_pairs_upto(student, academic_year, term_number):
        if (yr, tm) >= target:
            break
        due = (_base_due_for_term(student, yr, tm) + _class_extras_for_term(student, yr, tm) + _adjustments_for_term(student, yr, tm)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        paid = _payments_for_term(student, yr, tm)
        opening = (opening + paid - due).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return opening


def _public_holiday_settings():
    raw = get_system_setting('public_holiday_settings', {}) or {}
    if not isinstance(raw, dict):
        raw = {}
    country_code = str(raw.get('country_code') or 'UG').strip().upper() or 'UG'
    subdivisions = raw.get('subdivision_code')
    return {
        'enabled': bool(raw.get('enabled', True)),
        'country_code': country_code,
        'subdivision_code': (str(subdivisions).strip().upper() if subdivisions else None),
    }


def _fetch_public_holidays(country_code, year):
    url = f'https://date.nager.at/api/v3/PublicHolidays/{int(year)}/{country_code}'
    r = requests.get(url, timeout=15)
    r.raise_for_status()
    payload = r.json()
    return payload if isinstance(payload, list) else []


def _sync_public_holiday_events(term):
    cfg = _public_holiday_settings()
    if not cfg['enabled']:
        return
    break_days = max(0, int(term.holiday_break_days or 0))
    range_end = term.end_date + timedelta(days=break_days)
    years = sorted({term.start_date.year, range_end.year})
    for yr in years:
        try:
            holidays = _fetch_public_holidays(cfg['country_code'], yr)
        except Exception:
            logger.warning("Public holiday sync failed for %s %s", cfg['country_code'], yr)
            continue
        for item in holidays:
            day_raw = item.get('date')
            if not day_raw:
                continue
            try:
                day = date.fromisoformat(str(day_raw))
            except Exception:
                continue
            if day < term.start_date or day > range_end:
                continue
            local_name = (item.get('localName') or item.get('name') or 'Public holiday').strip()
            title = f"Public Holiday: {local_name} ({day.isoformat()})"
            note = f"System-synced public holiday for {cfg['country_code']}."
            _upsert_system_event(
                title=title,
                defaults={
                    'description': note,
                    'start_date': day,
                    'end_date': day,
                    'audience_roles': [],
                    'is_published': True,
                    'image_url': None,
                    'created_by': None,
                },
            )


def _term_system_event_title(term, kind):
    prefix = f"Academic Term {term.term_number} {term.academic_year}"
    if kind == 'start':
        return f"{prefix} begins"
    if kind == 'end':
        return f"{prefix} ends"
    if kind == 'break':
        return f"{prefix} holiday break"
    raise ValueError(f"Unsupported term event kind: {kind}")


def _upsert_system_event(*, title, defaults):
    qs = Event.objects.filter(title=title, created_by__isnull=True).order_by('id')
    obj = qs.first()
    if obj is None:
        return Event.objects.create(title=title, **defaults)
    changed = []
    for field, value in defaults.items():
        if getattr(obj, field) != value:
            setattr(obj, field, value)
            changed.append(field)
    if changed:
        obj.save(update_fields=changed + ['updated_at'])
    dup_ids = list(qs.values_list('id', flat=True)[1:])
    if dup_ids:
        Event.objects.filter(id__in=dup_ids).delete()
    return obj


def _sync_term_calendar_events(term):
    base_note = (
        f"System-generated from Academic Term {term.term_number}/{term.academic_year}. "
        "Edit the term to keep this calendar entry aligned."
    )
    start_title = _term_system_event_title(term, 'start')
    end_title = _term_system_event_title(term, 'end')
    break_title = _term_system_event_title(term, 'break')

    _upsert_system_event(
        title=start_title,
        defaults={
            'description': f"{base_note} Classes open on this date.",
            'start_date': term.start_date,
            'end_date': term.start_date,
            'audience_roles': [],
            'is_published': True,
            'image_url': None,
            'created_by': None,
        },
    )
    _upsert_system_event(
        title=end_title,
        defaults={
            'description': f"{base_note} Teaching for the term closes on this date.",
            'start_date': term.end_date,
            'end_date': term.end_date,
            'audience_roles': [],
            'is_published': True,
            'image_url': None,
            'created_by': None,
        },
    )

    break_days = max(0, int(term.holiday_break_days or 0))
    if break_days > 0:
        break_start = term.end_date + timedelta(days=1)
        break_end = term.end_date + timedelta(days=break_days)
        _upsert_system_event(
            title=break_title,
            defaults={
                'description': f"{base_note} Holiday break after term close.",
                'start_date': break_start,
                'end_date': break_end,
                'audience_roles': [],
                'is_published': True,
                'image_url': None,
                'created_by': None,
            },
        )
    else:
        Event.objects.filter(title=break_title, created_by__isnull=True).delete()
    _sync_public_holiday_events(term)


def _term_overlaps_existing(*, start_date, end_date, exclude_term_id=None):
    qs = AcademicTerm.objects.all()
    if exclude_term_id is not None:
        qs = qs.exclude(id=exclude_term_id)
    return qs.filter(start_date__lte=end_date, end_date__gte=start_date).exists()


def _serialize_term_calendar(term):
    today = timezone.localdate()
    weekends = []
    instructional_days = 0
    cursor = term.start_date
    while cursor <= term.end_date:
        if cursor.weekday() >= 5:
            weekends.append(cursor.isoformat())
        else:
            instructional_days += 1
        cursor += timedelta(days=1)

    break_days = max(0, int(term.holiday_break_days or 0))
    break_start = term.end_date + timedelta(days=1) if break_days > 0 else None
    break_end = term.end_date + timedelta(days=break_days) if break_days > 0 else None

    events_qs = Event.objects.filter(
        start_date__lte=(break_end or term.end_date),
    ).filter(
        Q(end_date__isnull=True, start_date__gte=term.start_date) | Q(end_date__gte=term.start_date)
    ).order_by('start_date', 'end_date', 'title')

    timetable_qs = Timetable.objects.filter(is_active=True, academic_year=term.academic_year, term_number=term.term_number).order_by('school_class__level', 'section', 'id')

    if today < term.start_date:
        status_label = 'upcoming'
    elif today > term.end_date:
        status_label = 'completed'
    else:
        status_label = 'active'

    return {
        'term': AcademicTermSerializer(term).data,
        'status': status_label,
        'today': today.isoformat(),
        'today_in_term': term.start_date <= today <= term.end_date,
        'instructional_days': instructional_days,
        'weekend_days': weekends,
        'weekend_count': len(weekends),
        'holiday_break': {
            'days': break_days,
            'start_date': break_start.isoformat() if break_start else None,
            'end_date': break_end.isoformat() if break_end else None,
        },
        'events': EventSerializer(events_qs, many=True).data,
        'timetables': TimetableSerializer(timetable_qs, many=True).data,
    }


def _is_placeholder_twilio_sid(value):
    value = str(value or '').strip()
    return (not value) or value == 'ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'


def _is_placeholder_twilio_secret(value):
    value = str(value or '').strip()
    return (not value) or value == 'your_auth_token'


def _is_placeholder_twilio_number(value):
    value = str(value or '').strip()
    return (not value) or value == '+15017122661'


def _email_transport_meta():
    smtp_cred = get_active_api_credential('gmail_smtp') or get_active_api_credential('email_smtp')
    if smtp_cred:
        return {
            'email_transport': smtp_cred.get_service_name_display(),
            'email_delivery_mode': 'live-smtp',
            'email_live_ready': True,
        }

    backend = str(getattr(settings, 'EMAIL_BACKEND', '') or '').strip()
    if backend == 'django.core.mail.backends.console.EmailBackend':
        return {
            'email_transport': 'Django Console Backend',
            'email_delivery_mode': 'console',
            'email_live_ready': False,
        }
    if backend == 'django.core.mail.backends.smtp.EmailBackend':
        return {
            'email_transport': 'Django SMTP Backend',
            'email_delivery_mode': 'django-smtp',
            'email_live_ready': True,
        }
    return {
        'email_transport': backend or 'Not configured',
        'email_delivery_mode': 'unknown',
        'email_live_ready': False,
    }


def _sms_transport_meta():
    meg = get_active_api_credential('megasms')
    if meg and (meg.api_key or '').strip():
        return {
            'sms_transport': meg.get_service_name_display(),
            'sms_delivery_mode': 'live-api',
            'sms_live_ready': True,
        }

    twilio_cred = get_active_api_credential('twilio_sms')
    if twilio_cred:
        sid = (twilio_cred.client_id or '').strip()
        token = (twilio_cred.client_secret or '').strip()
        from_number = ((twilio_cred.extra_data or {}).get('from_number') or '').strip()
    else:
        sid = str(getattr(settings, 'TWILIO_ACCOUNT_SID', '') or '').strip()
        token = str(getattr(settings, 'TWILIO_AUTH_TOKEN', '') or '').strip()
        from_number = str(getattr(settings, 'TWILIO_PHONE_NUMBER', '') or '').strip()

    live_ready = not (
        _is_placeholder_twilio_sid(sid)
        or _is_placeholder_twilio_secret(token)
        or _is_placeholder_twilio_number(from_number)
    )
    return {
        'sms_transport': 'Twilio SMS',
        'sms_delivery_mode': 'live-api' if live_ready else 'unconfigured',
        'sms_live_ready': bool(live_ready),
    }


def _handover_cache_key(kind, obj_id, token):
    return f"handover:{kind}:{obj_id}:{token}"


def _issue_handover_token(kind, obj_id, payload, ttl_seconds=15 * 60):
    token = secrets.token_urlsafe(16)
    cache.set(_handover_cache_key(kind, obj_id, token), payload, timeout=ttl_seconds)
    return token


def _get_handover_payload(kind, obj_id, token):
    if not token:
        return None
    return cache.get(_handover_cache_key(kind, obj_id, token))


ADMIN_ROLE_LIST = ['admin', 'director', 'headteacher', 'deputy', 'dos']


ADMIN_ROLES = set(ADMIN_ROLE_LIST)


PASSWORD_ADMIN_ROLES = {'superadmin', 'director', 'headteacher', 'dos'}


def is_admin_role(role: Optional[str]) -> bool:
    return bool(role) and role in ADMIN_ROLES


def can_manage_passwords(user) -> bool:
    role = get_role(user)
    return bool(user and user.is_authenticated and (user.is_superuser or role in PASSWORD_ADMIN_ROLES))


PRIVILEGED_TARGET_ROLES = {'superadmin', 'director', 'headteacher', 'dos'}


def can_reset_user_password(actor, target_user) -> bool:
    """Password admins may reset regular staff; privileged tiers require a superuser actor."""
    if not can_manage_passwords(actor):
        return False
    if actor.is_superuser:
        return True
    try:
        target_role = target_user.profile.role
    except Exception:
        target_role = None
    return target_role not in PRIVILEGED_TARGET_ROLES


def get_system_setting(key, default=None):
    """
    Read a system setting with a small cache for performance.
    """
    ck = f"sysset:{key}"
    cached = cache.get(ck, None)
    if cached is not None:
        return cached
    obj = SystemSetting.objects.filter(key=key).first()
    val = obj.value if obj else default
    cache.set(ck, val, timeout=60)
    return val


def _notif_prefs_for(user):
    """
    Returns merged notification prefs with defaults.
    """
    defaults = {'in_app': True, 'finance': True, 'academic': True, 'events': True, 'security': True, 'system': True}
    try:
        prefs = getattr(getattr(user, 'profile', None), 'notification_prefs', None) or {}
    except Exception:
        prefs = {}
    out = dict(defaults)
    if isinstance(prefs, dict):
        out.update({k: bool(v) for k, v in prefs.items() if k in out})
    return out


def notify_user(
    user,
    *,
    category='system',
    title,
    message=None,
    link_page=None,
    link_object_id=None,
    meta=None,
    force=False,
    student=None,
    school_class=None,
    event_key=None,
):
    """
    Create an in-app notification for a single user, respecting per-user prefs.
    """
    if not user:
        return None
    prefs = _notif_prefs_for(user)
    if not force:
        if not prefs.get('in_app', True):
            return None
        if category in prefs and not prefs.get(category, True):
            return None
    if student and not school_class:
        school_class = getattr(student, 'current_class', None)
    payload = dict(meta or {})
    if student:
        payload.setdefault('student_id', student.id)
        payload.setdefault('student_system_id', getattr(student, 'student_id', None))
        payload.setdefault('student_name', f"{getattr(student, 'first_name', '')} {getattr(student, 'last_name', '')}".strip())
    if school_class:
        payload.setdefault('class_id', school_class.id)
        payload.setdefault('class_level', getattr(school_class, 'level', None))
    if event_key:
        payload.setdefault('event_key', event_key)
        existing = Notification.objects.filter(user=user, event_key=event_key).order_by('-created_at').first()
        if existing:
            changed = False
            if title and existing.title != title[:180]:
                existing.title = title[:180]
                changed = True
            if message is not None and existing.message != message:
                existing.message = message
                changed = True
            if link_page is not None and existing.link_page != link_page:
                existing.link_page = link_page
                changed = True
            if link_object_id is not None and existing.link_object_id != link_object_id:
                existing.link_object_id = link_object_id
                changed = True
            if student is not None and getattr(existing, 'student_id', None) != getattr(student, 'id', None):
                existing.student = student
                changed = True
            if school_class is not None and getattr(existing, 'school_class_id', None) != getattr(school_class, 'id', None):
                existing.school_class = school_class
                changed = True
            if getattr(existing, 'meta', None) != payload:
                setattr(existing, 'meta', payload)
                changed = True
            if changed:
                existing.save(update_fields=['title', 'message', 'link_page', 'link_object_id', 'student', 'school_class', 'meta'])
            return existing
    return Notification.objects.create(
        user=user,
        category=category,
        title=title[:180],
        message=message,
        student=student,
        school_class=school_class,
        link_page=link_page,
        link_object_id=link_object_id,
        event_key=event_key,
        meta=payload,
    )


def notify_roles(
    roles,
    *,
    category='system',
    title,
    message=None,
    link_page=None,
    link_object_id=None,
    meta=None,
    force=False,
    student=None,
    school_class=None,
    event_key=None,
):
    """
    Broadcast to all users whose profile.role is in roles.
    """
    roles = list(roles or [])
    if not roles:
        return 0
    users = User.objects.filter(profile__role__in=roles).distinct()
    n = 0
    for u in users:
        if notify_user(
            u,
            category=category,
            title=title,
            message=message,
            link_page=link_page,
            link_object_id=link_object_id,
            meta=meta,
            force=force,
            student=student,
            school_class=school_class,
            event_key=event_key,
        ):
            n += 1
    return n


def _normalize_username_part(value):
    cleaned = re.sub(r'[^a-z0-9]+', '.', str(value or '').strip().lower())
    cleaned = re.sub(r'\.+', '.', cleaned).strip('.')
    return cleaned


def _recommended_username(first_name='', last_name='', role='user'):
    first = _normalize_username_part(first_name)
    last = _normalize_username_part(last_name)
    if first and last:
        base = f'{first}.{last}'
    else:
        base = first or last or _normalize_username_part(role) or 'user'
    base = base[:30].strip('.')
    return base or 'user'


def _unique_username(base, fallback='user'):
    root = (_normalize_username_part(base) or _normalize_username_part(fallback) or 'user')[:30].strip('.')
    root = root or 'user'
    candidate = root
    counter = 2
    while User.objects.filter(username=candidate).exists():
        suffix = f'.{counter}'
        trimmed = root[: max(1, 30 - len(suffix))].rstrip('.')
        candidate = f'{trimmed}{suffix}'
        counter += 1
    return candidate


class IsSuperUser(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser:
            return True
        # App-level "Super Admin" (profile role) should have super-admin privileges
        # in the SPA even if not a Django admin superuser.
        try:
            return getattr(getattr(request.user, 'profile', None), 'role', None) == 'superadmin'
        except Exception:
            return False


class IsFinanceUser(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser:
            return True
        try:
            return getattr(getattr(request.user, 'profile', None), 'role', None) in (['bursar', 'superadmin'] + ADMIN_ROLE_LIST)
        except UserProfile.DoesNotExist:
            return False


class IsPayrollUser(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if request.user.is_superuser:
            return True
        role = get_role(request.user)
        return role in ['superadmin', 'director', 'headteacher', 'bursar']


class IsStaffAdmin(permissions.BasePermission):
    """
    Superadmin + admin-like roles + reception/bursar (for staff operations).
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if IsSuperUser().has_permission(request, view):
            return True
        role = get_role(request.user)
        return bool(role) and (is_admin_role(role) or role in ['reception', 'bursar'])


class IsStaffAdminOrTeacherReadOnly(permissions.BasePermission):
    """
    Allow staff admins full access, and teachers read-only access.
    Useful for reference data like subjects/class-subjects.
    """

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if IsStaffAdmin().has_permission(request, view):
            return True
        role = get_role(request.user)
        if role == 'teacher' and request.method in permissions.SAFE_METHODS:
            return True
        return False


class CanManagePromotions(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and has_promotion_permission(request.user))


class CanManageTerms(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and has_term_management_permission(request.user))


class CanManageReportCards(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and has_report_card_permission(request.user))


class CanManageGrading(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and has_grading_permission(request.user))


def get_role(user):
    if not user or not user.is_authenticated:
        return None
    if user.is_superuser:
        return 'superadmin'
    try:
        return user.profile.role
    except UserProfile.DoesNotExist:
        return None


def get_teacher_scope(user): 
    """ 
    Returns (class_level, section) for a teacher user.
    Preference order:
    1) Class-teacher assignment (Teacher.is_class_teacher + class_teacher_class)
    2) Teacher.assigned_class like 'P.4A'
    """ 
    if not user or not user.is_authenticated:
        return None, None
    try:
        t = user.teacher_profile
    except Exception:
        return None, None

    # Prefer class-teacher assignment if present. 
    try: 
        if getattr(t, 'is_class_teacher', False) and getattr(t, 'class_teacher_class', None): 
            lvl = getattr(t.class_teacher_class, 'level', None) 
            sec = (getattr(t, 'class_teacher_section', '') or '').strip().upper() 
            return lvl, sec 
    except Exception: 
        pass 
 
    raw = (t.assigned_class or '').strip().upper().replace(' ', '') 
    if not raw:
        return None, None

    # Sections are optional. Accept "P.4A" or "P.4".
    m = re.match(r'^(P\.?\d)([A-Z])?$', raw)
    if not m:
        return None, None

    lvl = m.group(1)
    if lvl.startswith('P') and not lvl.startswith('P.'):
        lvl = lvl.replace('P', 'P.', 1)
    sec = m.group(2) or ''
    return lvl, sec


def get_student_scope(user):
    """
    Returns (student_obj, class_level, section) for a student portal user.
    Convention: student user.username == Student.student_id
    """
    if not user or not user.is_authenticated:
        return None, None, None
    try:
        role = user.profile.role
    except Exception:
        role = None
    if role != 'student':
        return None, None, None
    sid = (user.username or '').strip()
    if not sid:
        return None, None, None
    stu = Student.objects.select_related('current_class').filter(student_id=sid).first()
    if not stu or not stu.current_class:
        return stu, None, None
    # Section can be blank for schools without sections.
    sec = (stu.section or '').strip().upper()
    return stu, stu.current_class.level, sec


def _students_for_parent_user(user):
    """
    Students a parent user may see: explicit guardian links OR phone match.
    Returns a Student queryset (empty when no access) or None when the user
    is not a parent at all. Single source of truth for guardian scoping.
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    try:
        role = user.profile.role
    except Exception:
        role = None
    if role != 'parent':
        return None
    student_ids = set(
        StudentGuardianLink.objects.filter(parent_user=user, is_active=True).values_list('student_id', flat=True)
    )
    try:
        phone = user.profile.phone_number
    except Exception:
        phone = None
    if phone:
        student_ids.update(
            Student.objects.filter(Q(parent_phone=phone) | Q(parent_phone2=phone)).values_list('id', flat=True)
        )
    if not student_ids:
        return Student.objects.none()
    return Student.objects.filter(id__in=student_ids)


def _guardian_emails_for_student(student):
    """Email addresses of a student's guardians: guardian links first, phone fallback."""
    emails = []
    try:
        for link in StudentGuardianLink.objects.filter(
            student=student, is_active=True, parent_user__isnull=False
        ).select_related('parent_user__profile'):
            u = link.parent_user
            prof = getattr(u, 'profile', None)
            email = (getattr(prof, 'email_address', None) or getattr(u, 'email', '') or '').strip()
            if email and email not in emails:
                emails.append(email)
    except Exception:
        pass
    if not emails:
        for phone_field in ('parent_phone', 'parent_phone2'):
            phone = (getattr(student, phone_field, None) or '').strip()
            if not phone:
                continue
            for prof in UserProfile.objects.filter(role='parent', phone_number=phone):
                email = (prof.email_address or (prof.user.email if prof.user_id else '') or '').strip()
                if email and email not in emails:
                    emails.append(email)
    return emails


def _parse_positive_amount(value):
    """Return a Decimal > 0 from client input, or None when invalid."""
    try:
        amt = Decimal(str(value))
    except Exception:
        return None
    if not amt.is_finite() or amt <= 0:
        return None
    return amt.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def _to_decimal(value, default='0.00'):
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal(str(default))


def _coerce_event_datetime(value):
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    try:
        if timezone.is_naive(value):
            return timezone.make_aware(value, timezone.get_current_timezone())
    except Exception:
        pass
    return value


def _payment_method_label(method):
    labels = {
        'cash': 'Cash',
        'bank': 'Bank',
        'mtn_momo': 'MTN MoMo',
        'airtel_money': 'Airtel Money',
        'other': 'Other',
    }
    key = (method or '').strip().lower()
    return labels.get(key, key or 'Other')


def _normalize_msisdn(value):
    raw = ''.join(ch for ch in str(value or '') if ch.isdigit())
    if not raw:
        return ''
    if raw.startswith('256'):
        return raw
    if raw.startswith('0') and len(raw) >= 10:
        return '256' + raw[1:]
    if raw.startswith('7') and len(raw) == 9:
        return '256' + raw
    return raw


def _next_receipt_number(payment):
    d = timezone.localdate()
    return f"RCPT-{d.strftime('%Y%m%d')}-{payment.id:06d}"


def _mobile_provider_success(value):
    norm = str(value or '').strip().lower()
    return norm in {'success', 'successful', 'completed', 'complete', 'approved', 'received', 'paid', 'ok'}


def _mobile_provider_failure(value):
    norm = str(value or '').strip().lower()
    return norm in {'failed', 'failure', 'cancelled', 'rejected', 'declined', 'timeout', 'timed_out', 'expired', 'error'}


def _get_parent_contacts(student):
    phones = []
    emails = []
    if not student:
        return {'phones': phones, 'emails': emails}
    for phone in [getattr(student, 'parent_phone', None), getattr(student, 'parent_phone2', None)]:
        phone = (phone or '').strip()
        if phone and phone not in phones:
            phones.append(phone)
    for link in StudentGuardianLink.objects.select_related('parent_user', 'parent_user__profile').filter(student=student, is_active=True):
        try:
            prof = link.parent_user.profile
        except Exception:
            prof = None
        email = ((getattr(prof, 'email_address', None) or getattr(link.parent_user, 'email', None)) or '').strip()
        phone = (getattr(prof, 'phone_number', None) or '').strip()
        if email and email not in emails:
            emails.append(email)
        if phone and phone not in phones:
            phones.append(phone)
    return {'phones': phones, 'emails': emails}


def _record_fee_reminder_log(*, student, created_by=None, channel='sms', status_v='sent', recipient=None, message=None, invoice=None, plan=None, installment=None, promise=None, provider=None, metadata=None):
    return FeeReminderLog.objects.create(
        student=student,
        invoice=invoice,
        plan=plan,
        installment=installment,
        promise=promise,
        academic_year=getattr(invoice, 'academic_year', None) or getattr(plan, 'academic_year', None) or getattr(promise, 'academic_year', None),
        term_number=getattr(invoice, 'term_number', None) or getattr(plan, 'term_number', None) or getattr(promise, 'term_number', None),
        channel=channel,
        status=status_v,
        recipient=recipient,
        message=message,
        provider=provider,
        metadata=metadata or {},
        created_by=created_by,
    )


def _term_attendance_percentage(student, academic_term):
    """
    Real attendance percentage for a term: present days / actually-marked days.
    Returns 0.0 when nothing has been marked yet (the old version divided a
    present-day count by a hardcoded 100, so 'attendance %' was fiction).
    """
    if not student or not academic_term:
        return 0.0
    start, end = getattr(academic_term, 'start_date', None), getattr(academic_term, 'end_date', None)
    if not start or not end:
        return 0.0
    qs = Attendance.objects.filter(student=student, date__range=(start, end))
    marked = qs.count()
    if marked <= 0:
        return 0.0
    present = qs.filter(status__iexact='present').count()
    return round((present / marked) * 100.0, 2)


def _sync_installment_item_status(item, *, save=True):
    if not item:
        return item
    due = getattr(item, 'due_date', None)
    amount = _to_decimal(getattr(item, 'amount', 0))
    paid = _to_decimal(getattr(item, 'amount_paid', 0))
    today = timezone.localdate()

    if getattr(item, 'status', None) == 'cancelled':
        return item
    if amount <= 0 or paid >= amount:
        # Zero-cost installments are complete by definition, not overdue.
        item.amount_paid = amount
        item.status = 'paid'
        if not item.paid_at:
            item.paid_at = timezone.now()
    elif paid > 0:
        item.status = 'partial'
        item.paid_at = None
    elif due and due < today:
        item.status = 'overdue'
        item.paid_at = None
    else:
        item.status = 'pending'
        item.paid_at = None

    if save:
        item.save(update_fields=['amount_paid', 'status', 'paid_at', 'updated_at'])
    return item


def _sync_installment_plan_status(plan, *, save=True):
    if not plan or getattr(plan, 'status', None) == 'cancelled':
        return plan
    items = list(plan.items.all())
    if items and all((it.status == 'paid') for it in items):
        plan.status = 'completed'
    elif any((it.status == 'overdue') for it in items):
        plan.status = 'defaulted'
    else:
        plan.status = 'active'
    if save:
        plan.save(update_fields=['status', 'updated_at'])
    return plan


def _refresh_finance_commitments(student, academic_year, term_number):
    if not student or not academic_year or not term_number:
        return
    total_paid = _to_decimal(
        Payment.objects.filter(
            student=student,
            academic_year=academic_year,
            term_number=term_number,
            status__in=['received', 'approved'],
        ).aggregate(s=Sum('amount'))['s']
        or Decimal('0.00')
    )
    remaining = total_paid
    items = list(
        InstallmentPlanItem.objects.select_related('plan')
        .filter(plan__student=student, plan__academic_year=academic_year, plan__term_number=term_number)
        .exclude(plan__status='cancelled')
        .order_by('due_date', 'plan__created_at', 'id')
    )
    touched_plan_ids = set()
    for item in items:
        amount = _to_decimal(item.amount)
        paid_now = min(amount, remaining) if remaining > 0 else Decimal('0.00')
        remaining = (remaining - paid_now).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP) if remaining > 0 else Decimal('0.00')
        if item.amount_paid != paid_now:
            item.amount_paid = paid_now
        _sync_installment_item_status(item, save=True)
        touched_plan_ids.add(item.plan_id)

    for plan_id in touched_plan_ids:
        plan = InstallmentPlan.objects.filter(id=plan_id).first()
        if plan:
            _sync_installment_plan_status(plan, save=True)

    promises = FeePromise.objects.select_related('installment').filter(student=student, academic_year=academic_year, term_number=term_number)
    today = timezone.localdate()
    for promise in promises:
        if promise.status == 'cancelled':
            continue
        new_status = promise.status
        fulfilled_at = promise.fulfilled_at
        if promise.installment_id and promise.installment:
            inst_status = promise.installment.status
            if inst_status == 'paid':
                new_status = 'kept'
                fulfilled_at = promise.installment.paid_at or timezone.now()
            elif inst_status == 'cancelled':
                new_status = 'cancelled'
            elif promise.promised_for and promise.promised_for < today and inst_status in ['pending', 'overdue']:
                new_status = 'missed'
                fulfilled_at = None
            else:
                new_status = 'open'
                fulfilled_at = None
        elif promise.promised_for and promise.promised_for < today and promise.status == 'open':
            new_status = 'missed'
        if new_status != promise.status or fulfilled_at != promise.fulfilled_at:
            promise.status = new_status
            promise.fulfilled_at = fulfilled_at
            promise.save(update_fields=['status', 'fulfilled_at', 'updated_at'])


def _build_cashbook_snapshot(close_date, *, cashier=None, opening_cash=None, counted_cash_on_hand=None):
    close_date = close_date or timezone.localdate()
    opening_cash = _to_decimal(opening_cash or 0)
    counted_cash_on_hand = _to_decimal(counted_cash_on_hand or 0)

    payments_qs = Payment.objects.select_related('student', 'received_by', 'deposit_batch').filter(
        received_at__date=close_date,
        status__in=['received', 'approved'],
    ).order_by('received_at', 'id')
    if cashier:
        payments_qs = payments_qs.filter(received_by=cashier)

    expenses_qs = Expense.objects.select_related('category', 'created_by').filter(
        expense_date=close_date,
        status='approved',
    ).order_by('expense_date', 'id')
    if cashier:
        expenses_qs = expenses_qs.filter(created_by=cashier)

    method_rows = {}
    cashier_rows = {}
    cash_received_total = Decimal('0.00')
    non_cash_received_total = Decimal('0.00')
    payment_count = 0
    for payment in payments_qs:
        amount = _to_decimal(payment.amount)
        payment_count += 1
        method_key = (payment.method or 'other').strip().lower() or 'other'
        method_rec = method_rows.setdefault(method_key, {'method': method_key, 'method_label': _payment_method_label(method_key), 'count': 0, 'total_amount': Decimal('0.00')})
        method_rec['count'] += 1
        method_rec['total_amount'] += amount

        cashier_name = getattr(getattr(payment, 'received_by', None), 'username', None) or 'Unassigned'
        cashier_rec = cashier_rows.setdefault(cashier_name, {'cashier_name': cashier_name, 'count': 0, 'total_amount': Decimal('0.00')})
        cashier_rec['count'] += 1
        cashier_rec['total_amount'] += amount

        if method_key == 'cash':
            cash_received_total += amount
        else:
            non_cash_received_total += amount

    expense_total = Decimal('0.00')
    expense_count = 0
    expenses_by_category = {}
    for expense in expenses_qs:
        amount = _to_decimal(expense.amount)
        expense_count += 1
        expense_total += amount
        cat_name = getattr(getattr(expense, 'category', None), 'name', None) or 'Uncategorised'
        cat_rec = expenses_by_category.setdefault(cat_name, {'category': cat_name, 'count': 0, 'total_amount': Decimal('0.00')})
        cat_rec['count'] += 1
        cat_rec['total_amount'] += amount

    batch_qs = DepositBatch.objects.filter(deposit_date=close_date).order_by('id')
    if cashier:
        batch_qs = batch_qs.filter(payments__received_by=cashier).distinct()
    deposit_batches = []
    deposit_batch_total = Decimal('0.00')
    for batch in batch_qs:
        total = _to_decimal(batch.payments.filter(status__in=['received', 'approved']).aggregate(s=Sum('amount'))['s'] or 0)
        count = batch.payments.filter(status__in=['received', 'approved']).count()
        deposit_batch_total += total
        deposit_batches.append({
            'batch_id': batch.id,
            'batch_name': batch.name or f'Batch #{batch.id}',
            'payments_count': count,
            'total_amount': str(total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            'is_posted': bool(batch.is_posted),
            'reference': batch.reference,
        })

    expected_cash_on_hand = (opening_cash + cash_received_total - expense_total).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    variance_amount = (counted_cash_on_hand - expected_cash_on_hand).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    return {
        'close_date': close_date.isoformat(),
        'cashier_id': getattr(cashier, 'id', None),
        'cashier_username': getattr(cashier, 'username', None),
        'opening_cash': str(opening_cash.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'counted_cash_on_hand': str(counted_cash_on_hand.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'cash_received_total': str(cash_received_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'non_cash_received_total': str(non_cash_received_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'approved_expense_total': str(expense_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'expected_cash_on_hand': str(expected_cash_on_hand),
        'variance_amount': str(variance_amount),
        'deposit_batch_total': str(deposit_batch_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'payment_count': payment_count,
        'expense_count': expense_count,
        'by_method': [
            {
                'method': r['method'],
                'method_label': r['method_label'],
                'count': r['count'],
                'total_amount': str(r['total_amount'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            }
            for r in sorted(method_rows.values(), key=lambda x: x['method_label'])
        ],
        'by_cashier': [
            {
                'cashier_name': r['cashier_name'],
                'count': r['count'],
                'total_amount': str(r['total_amount'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            }
            for r in sorted(cashier_rows.values(), key=lambda x: x['cashier_name'])
        ],
        'deposit_batches': deposit_batches,
        'expenses_by_category': [
            {
                'category': r['category'],
                'count': r['count'],
                'total_amount': str(r['total_amount'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            }
            for r in sorted(expenses_by_category.values(), key=lambda x: x['category'])
        ],
    }


def _build_credential_health_summary():
    def gateway_item(code, label, service_name):
        cred = APICredential.objects.filter(service_name=service_name).order_by('-is_active', '-updated_at').first()
        if not cred:
            return {
                'code': code,
                'label': label,
                'configured': False,
                'verified': False,
                'callback_ready': False,
                'callback_url': None,
                'readiness_label': 'Not configured',
                'detail': 'No credential saved yet.',
            }
        extra = cred.extra_data if isinstance(cred.extra_data, dict) else {}
        callback_url = str(extra.get('callback_url') or '').strip() or None
        callback_ready = bool(
            callback_url
            and callback_url.startswith('https://')
            and 'localhost' not in callback_url
            and '127.0.0.1' not in callback_url
        )
        verified = bool(cred.is_active and cred.last_verify_ok is True)
        detail_bits = [
            'configured' if cred.is_active else 'inactive',
            'verified' if verified else 'not verified',
            'callback ready' if callback_ready else 'callback missing/private',
        ]
        return {
            'code': code,
            'label': label,
            'configured': True,
            'verified': verified,
            'callback_ready': callback_ready,
            'callback_url': callback_url,
            'readiness_label': 'Ready' if (verified and callback_ready) else 'Needs attention',
            'detail': ', '.join(detail_bits),
        }

    def item(code, label, service_names):
        cred = (
            APICredential.objects.filter(service_name__in=service_names)
            .order_by('-is_active', '-updated_at')
            .first()
        )
        last_failure = (
            APICredentialHealthLog.objects.filter(service_name__in=service_names, is_ok=False)
            .order_by('-verified_at', '-id')
            .first()
        )
        if not cred:
            return {
                'code': code,
                'label': label,
                'configured': False,
                'is_active': False,
                'status': 'missing',
                'status_label': 'Not configured',
                'service_name': None,
                'service_label': None,
                'last_verified_at': None,
                'last_verify_ok': None,
                'detail': 'No credential saved yet.',
                'updated_at': None,
                'last_failure_at': getattr(last_failure, 'verified_at', None),
                'last_failure_detail': getattr(last_failure, 'detail', None),
            }

        if not cred.is_active:
            status_key = 'inactive'
            status_label = 'Inactive'
        elif cred.last_verify_ok is True:
            status_key = 'healthy'
            status_label = 'Verified'
        elif cred.last_verify_ok is False:
            status_key = 'failing'
            status_label = 'Attention'
        else:
            status_key = 'unverified'
            status_label = 'Needs verification'

        detail = (cred.last_verify_detail or '').strip()
        if not detail:
            detail = {
                'inactive': 'Credential is saved but currently disabled.',
                'healthy': 'Credential is active and last verification succeeded.',
                'failing': 'Last verification failed. Check provider settings.',
                'unverified': 'Credential is saved but has not been verified yet.',
            }.get(status_key, '')

        return {
            'code': code,
            'label': label,
            'configured': True,
            'is_active': bool(cred.is_active),
            'status': status_key,
            'status_label': status_label,
            'service_name': cred.service_name,
            'service_label': cred.get_service_name_display(),
            'last_verified_at': cred.last_verified_at,
            'last_verify_ok': cred.last_verify_ok,
            'detail': detail,
            'updated_at': cred.updated_at,
            'last_failure_at': getattr(last_failure, 'verified_at', None),
            'last_failure_detail': getattr(last_failure, 'detail', None),
        }

    providers = [
        item('gmail', 'Gmail / Email', ['gmail_smtp', 'email_smtp']),
        item('mtn', 'MTN MoMo', ['mtn_momo']),
        item('airtel', 'Airtel Money', ['airtel_money']),
        item('sms', 'SMS Gateway', ['megasms', 'twilio_sms']),
    ]
    healthy_count = sum(1 for p in providers if p['status'] == 'healthy')
    attention_count = sum(1 for p in providers if p['status'] in ['failing', 'missing'])
    recent_failures = [
        {
            'service_name': log.service_name,
            'service_label': APICredential(service_name=log.service_name).get_service_name_display(),
            'detail': log.detail,
            'verified_at': log.verified_at,
            'verified_by_username': getattr(getattr(log, 'verified_by', None), 'username', None),
        }
        for log in APICredentialHealthLog.objects.select_related('verified_by').filter(is_ok=False).order_by('-verified_at', '-id')[:8]
    ]
    return {
        'providers': providers,
        'gateways': [
            gateway_item('mtn', 'MTN MoMo', 'mtn_momo'),
            gateway_item('airtel', 'Airtel Money', 'airtel_money'),
        ],
        'summary': {
            'healthy_count': healthy_count,
            'attention_count': attention_count,
            'configured_count': sum(1 for p in providers if p['configured']),
            'total_count': len(providers),
        },
        'recent_failures': recent_failures,
        'notifications': {
            'send_credentials_email_enabled': bool(get_system_setting('send_credentials_email', True)),
            'send_credentials_sms_enabled': bool(get_system_setting('send_credentials_sms', True)),
            'send_fee_reminder_sms_enabled': bool(get_system_setting('send_fee_reminder_sms', True)),
        },
    }


def _build_cashbook_handover(close_date, *, cashier=None):
    close_date = close_date or timezone.localdate()

    prior_qs = CashbookClose.objects.select_related('cashier', 'closed_by').filter(
        status='closed',
        close_date__lt=close_date,
    ).order_by('-close_date', '-created_at')
    if cashier:
        prior_qs = prior_qs.filter(cashier=cashier)
    prior_close = prior_qs.first()

    opening_cash_suggestion = _to_decimal(getattr(prior_close, 'counted_cash_on_hand', 0))

    pending_deposit_qs = DepositBatch.objects.filter(
        is_posted=False,
        deposit_date__lte=close_date,
    ).order_by('deposit_date', 'id')
    if cashier:
        pending_deposit_qs = pending_deposit_qs.filter(
            Q(created_by=cashier) | Q(payments__received_by=cashier)
        ).distinct()

    pending_deposits = []
    pending_deposit_total = Decimal('0.00')
    for batch in pending_deposit_qs[:12]:
        payments_qs = batch.payments.filter(status__in=['received', 'approved'])
        if cashier:
            payments_qs = payments_qs.filter(received_by=cashier)
        total = _to_decimal(payments_qs.aggregate(s=Sum('amount'))['s'] or 0)
        count = payments_qs.count()
        if cashier and count == 0:
            continue
        pending_deposit_total += total
        pending_deposits.append({
            'batch_id': batch.id,
            'batch_name': batch.name or f'Batch #{batch.id}',
            'deposit_date': batch.deposit_date.isoformat() if batch.deposit_date else None,
            'payments_count': count,
            'total_amount': str(total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            'is_posted': bool(batch.is_posted),
            'reference': batch.reference,
        })

    promise_qs = FeePromise.objects.select_related('student', 'installment').filter(
        status__in=['open', 'missed']
    )
    unresolved_promise_total = _to_decimal(promise_qs.aggregate(s=Sum('amount'))['s'] or 0)
    unresolved_promise_count = promise_qs.count()
    overdue_promise_count = promise_qs.filter(promised_for__lt=close_date).count()
    unresolved_promises = []
    for promise in promise_qs.order_by('promised_for', 'created_at')[:10]:
        unresolved_promises.append({
            'id': promise.id,
            'student_id': promise.student_id,
            'student_name': f"{promise.student.first_name} {promise.student.last_name}".strip(),
            'promised_for': promise.promised_for.isoformat() if promise.promised_for else None,
            'status': promise.status,
            'amount': str(_to_decimal(promise.amount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            'installment_label': getattr(getattr(promise, 'installment', None), 'label', None),
            'notes': promise.notes,
        })

    return {
        'close_date': close_date.isoformat(),
        'cashier_id': getattr(cashier, 'id', None),
        'cashier_username': getattr(cashier, 'username', None),
        'opening_cash_suggestion': str(opening_cash_suggestion.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'prior_close': {
            'id': getattr(prior_close, 'id', None),
            'close_date': prior_close.close_date.isoformat() if getattr(prior_close, 'close_date', None) else None,
            'counted_cash_on_hand': str(_to_decimal(getattr(prior_close, 'counted_cash_on_hand', 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            'variance_amount': str(_to_decimal(getattr(prior_close, 'variance_amount', 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            'cashier_username': getattr(getattr(prior_close, 'cashier', None), 'username', None),
            'notes': getattr(prior_close, 'notes', None),
        } if prior_close else None,
        'pending_deposit_count': len(pending_deposits),
        'pending_deposit_total': str(pending_deposit_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'pending_deposits': pending_deposits,
        'unresolved_promise_count': unresolved_promise_count,
        'overdue_promise_count': overdue_promise_count,
        'unresolved_promise_total': str(unresolved_promise_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
        'unresolved_promises': unresolved_promises,
    }


def _handover_alert_context(summary):
    summary = summary or {}
    alerts = []
    pending_deposit_count = int(summary.get('pending_deposit_count') or 0)
    unresolved_promise_count = int(summary.get('unresolved_promise_count') or 0)
    overdue_promise_count = int(summary.get('overdue_promise_count') or 0)
    prior_close = summary.get('prior_close') or {}
    prior_variance = _to_decimal((prior_close or {}).get('variance_amount') or 0)

    if pending_deposit_count > 0:
        alerts.append({
            'code': 'pending_deposits',
            'title': f'{pending_deposit_count} pending deposit batch(es)',
            'detail': f"UGX {float(summary.get('pending_deposit_total') or 0):,.0f} still waiting to be posted to bank.",
        })
    if unresolved_promise_count > 0:
        suffix = f' ({overdue_promise_count} overdue)' if overdue_promise_count > 0 else ''
        alerts.append({
            'code': 'fee_promises',
            'title': f'{unresolved_promise_count} unresolved fee promise(s){suffix}',
            'detail': f"UGX {float(summary.get('unresolved_promise_total') or 0):,.0f} still outstanding from parent commitments.",
        })
    if prior_variance != Decimal('0.00'):
        alerts.append({
            'code': 'prior_variance',
            'title': 'Previous cashbook closed with variance',
            'detail': f"Last recorded variance was UGX {float(prior_variance):,.0f}.",
        })
    return alerts


def _handover_alert_is_due(now=None):
    enabled = bool(get_system_setting('cashier_handover_alert_enabled', True))
    if not enabled:
        return False, 'disabled'
    now = now or timezone.localtime()
    cutoff_raw = str(get_system_setting('cashier_handover_alert_time', '16:30') or '16:30').strip()
    try:
        hh, mm = cutoff_raw.split(':', 1)
        cutoff_minutes = int(hh) * 60 + int(mm)
    except Exception:
        cutoff_raw = '16:30'
        cutoff_minutes = 16 * 60 + 30
    now_minutes = now.hour * 60 + now.minute
    return now_minutes >= cutoff_minutes, cutoff_raw


def _ensure_cashbook_handover_notification(request_user, summary):
    if not request_user or not getattr(request_user, 'is_authenticated', False):
        return None
    role = get_role(request_user)
    if role not in (['bursar', 'superadmin'] + ADMIN_ROLE_LIST):
        return None
    due, cutoff_raw = _handover_alert_is_due()
    if not due:
        return None
    alerts = _handover_alert_context(summary)
    if not alerts:
        return None
    close_date = str((summary or {}).get('close_date') or timezone.localdate().isoformat())
    cashier_scope = str((summary or {}).get('cashier_id') or 'school')
    event_key = f"cashier_handover:{cashier_scope}:{close_date}"
    title = f'Cashier handover reminder for {close_date}'
    message = ' · '.join(a['title'] for a in alerts[:3])
    meta = {
        'close_date': close_date,
        'cutoff_time': cutoff_raw,
        'alerts': alerts,
        'scope': cashier_scope,
        'pending_deposit_count': summary.get('pending_deposit_count'),
        'unresolved_promise_count': summary.get('unresolved_promise_count'),
    }
    return notify_user(
        request_user,
        category='finance',
        title=title,
        message=message,
        link_page='cashbook',
        meta=meta,
        event_key=event_key,
        force=True,
    )


def _build_student_finance_timeline(student, *, limit=300):
    events = []

    def push_event(event_at, kind, title, detail=None, amount=None, extra=None):
        dt = _coerce_event_datetime(event_at)
        if not dt:
            return
        events.append({
            'event_at': dt,
            'kind': kind,
            'title': title,
            'detail': detail,
            'amount': str(_to_decimal(amount).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)) if amount is not None else None,
            'extra': extra or {},
        })

    invoices = Invoice.objects.filter(student=student).order_by('-academic_year', '-term_number')
    for inv in invoices:
        push_event(
            inv.created_at or inv.updated_at,
            'invoice',
            f"Invoice opened for Term {inv.term_number} {inv.academic_year}",
            detail=f"Status: {inv.status}",
            amount=inv.amount_due,
            extra={
                'invoice_id': inv.id,
                'amount_paid': str(_to_decimal(inv.amount_paid).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'results_blocked': bool(inv.results_blocked),
            },
        )
        if inv.results_blocked and not inv.hold_logs.exists():
            push_event(
                inv.results_blocked_at or inv.updated_at,
                'results_hold',
                f"Results held for Term {inv.term_number} {inv.academic_year}",
                detail=inv.results_block_reason or 'Outstanding fees',
                extra={'invoice_id': inv.id, 'action': 'held'},
            )

    for payment in Payment.objects.filter(student=student).select_related('deposit_batch', 'approved_by', 'received_by').order_by('-received_at')[:200]:
        detail = f"Method: {_payment_method_label(payment.method)} | Status: {payment.status}"
        if payment.receipt_number:
            detail += f" | Receipt: {payment.receipt_number}"
        push_event(
            payment.received_at,
            'payment',
            f"Payment recorded for Term {payment.term_number or '-'} {payment.academic_year or ''}".strip(),
            detail=detail,
            amount=payment.amount,
            extra={
                'payment_id': payment.id,
                'status': payment.status,
                'reference': payment.reference,
                'deposit_batch_id': payment.deposit_batch_id,
            },
        )
        if payment.deposit_batch_id:
            push_event(
                getattr(payment.deposit_batch, 'deposit_date', None) or payment.received_at,
                'deposit_batch',
                f"Assigned to deposit batch {payment.deposit_batch.name or ('#' + str(payment.deposit_batch_id))}",
                detail=f"Batch reference: {payment.deposit_batch.reference or '-'}",
                amount=payment.amount,
                extra={'payment_id': payment.id, 'deposit_batch_id': payment.deposit_batch_id},
            )

    for adj in InvoiceAdjustment.objects.filter(student=student).order_by('-created_at')[:120]:
        push_event(
            adj.created_at,
            'adjustment',
            f"Adjustment: {adj.title or adj.kind}",
            detail=f"Term {adj.term_number} {adj.academic_year} | {'Active' if adj.is_active else 'Inactive'}",
            amount=adj.amount,
            extra={'adjustment_id': adj.id, 'kind': adj.kind},
        )

    for plan in InstallmentPlan.objects.filter(student=student).prefetch_related('items').order_by('-created_at')[:40]:
        push_event(
            plan.created_at,
            'installment_plan',
            plan.title or 'Installment plan created',
            detail=f"Term {plan.term_number} {plan.academic_year} | Status: {plan.status}",
            amount=plan.total_amount,
            extra={'plan_id': plan.id, 'status': plan.status},
        )
        for item in plan.items.all().order_by('due_date', 'id'):
            push_event(
                item.due_date,
                'installment_due',
                item.label or f"Installment due",
                detail=f"Plan #{plan.id} | Status: {item.status}",
                amount=item.amount,
                extra={'plan_id': plan.id, 'installment_id': item.id, 'status': item.status},
            )

    for promise in FeePromise.objects.filter(student=student).select_related('installment').order_by('-created_at')[:80]:
        push_event(
            promise.created_at,
            'fee_promise',
            f"Fee promise created for {promise.promised_for}",
            detail=f"Status: {promise.status}",
            amount=promise.amount,
            extra={'promise_id': promise.id, 'status': promise.status},
        )
        if promise.fulfilled_at:
            push_event(
                promise.fulfilled_at,
                'fee_promise_kept',
                f"Fee promise kept",
                detail=f"Originally promised for {promise.promised_for}",
                amount=promise.amount,
                extra={'promise_id': promise.id},
            )

    for reminder in FeeReminderLog.objects.filter(student=student).order_by('-created_at')[:120]:
        push_event(
            reminder.created_at,
            'reminder',
            f"Reminder sent via {reminder.channel.upper()}",
            detail=f"Status: {reminder.status} | Recipient: {reminder.recipient or '-'}",
            extra={'reminder_id': reminder.id, 'channel': reminder.channel, 'status': reminder.status},
        )

    for hold_log in ResultsHoldLog.objects.filter(invoice__student=student).select_related('invoice', 'acted_by').order_by('-acted_at')[:120]:
        inv = hold_log.invoice
        push_event(
            hold_log.acted_at,
            'results_hold',
            f"Results {hold_log.action} for Term {inv.term_number} {inv.academic_year}",
            detail=hold_log.reason or hold_log.source or '',
            extra={'invoice_id': inv.id, 'action': hold_log.action, 'acted_by': getattr(hold_log.acted_by, 'username', None)},
        )

    events.sort(key=lambda x: x['event_at'], reverse=True)
    out = []
    for ev in events[:limit]:
        item = dict(ev)
        item['event_at'] = timezone.localtime(ev['event_at']).isoformat()
        out.append(item)
    return out


def index(request):
    return render(request, 'school/index.html')


def get_client_ip(request):
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0]
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


def get_user_agent(request):
    return request.META.get('HTTP_USER_AGENT', 'Unknown')


def resolve_user_and_profile(identifier):
    ident = (identifier or '').strip()
    if not ident:
        return None, None

    user = None
    profile = None
    if '@' in ident:
        profile = (
            UserProfile.objects.select_related('user')
            .filter(Q(email_address__iexact=ident) | Q(user__email__iexact=ident))
            .first()
        )
        user = profile.user if profile else None
    elif ident.isdigit() and len(ident) >= 9:
        profile = UserProfile.objects.select_related('user').filter(phone_number=ident).first()
        user = profile.user if profile else None

    if not user:
        user = User.objects.filter(username__iexact=ident).first()
        if user and not profile:
            profile = UserProfile.objects.filter(user=user).first()

    return user, profile


def _clean_optional_email(value):
    email = (value or '').strip()
    if not email:
        return None
    validate_email(email)
    return email


def _guardian_contacts_for_student(student, parent_user=None):
    parent_user = parent_user or None
    parent_profile = None
    if parent_user is not None:
        parent_profile = UserProfile.objects.filter(user=parent_user).first()
    elif getattr(student, 'parent_phone', None):
        parent_profile = UserProfile.objects.filter(role='parent', phone_number=student.parent_phone).first()
        parent_user = parent_profile.user if parent_profile else None

    parent_email = None
    if parent_profile and parent_profile.email_address:
        parent_email = parent_profile.email_address
    elif parent_user and getattr(parent_user, 'email', None):
        parent_email = parent_user.email

    return {
        'parent_user': parent_user,
        'parent_profile': parent_profile,
        'parent_email': parent_email,
        'parent_phone': getattr(student, 'parent_phone', None),
        'parent_name': getattr(student, 'parent_name', None) or 'Parent/Guardian',
    }


def _build_portal_bundle_context(student, request, parent_email=None, parent_password=None, student_username=None, student_password=None):
    login_url = request.build_absolute_uri('/')
    return {
        'parent_name': student.parent_name or 'Parent/Guardian',
        'student_name': f'{student.first_name} {student.last_name}'.strip(),
        'student_id': student.student_id,
        'login_url': login_url,
        'phone_number': student.parent_phone,
        'email_address': parent_email,
        'password': parent_password or '(unchanged)',
        'student_username': student_username or student.student_id,
        'student_password': student_password or '(unchanged)',
        'password_reset_supported': True,
        'support_phone': student.parent_phone or '',
    }


def _build_staff_portal_bundle_context(*, request, display_name, role_label, username, password, email=None, phone=None):
    login_url = request.build_absolute_uri('/')
    return {
        'display_name': display_name or username,
        'role_label': role_label,
        'username': username,
        'password': password,
        'login_url': login_url,
        'email_address': email or '',
        'phone_number': phone or '',
        'password_reset_supported': True,
        'support_phone': phone or '',
    }


def _send_parent_portal_bundle(request, student, *, parent_email=None, parent_password=None, student_username=None, student_password=None, subject, mode_label):
    context = _build_portal_bundle_context(
        student,
        request,
        parent_email=parent_email,
        parent_password=parent_password,
        student_username=student_username,
        student_password=student_password,
    )
    context['mode_label'] = mode_label
    delivery = {
        'email_sent': False,
        'sms_sent': False,
        'email_attempted': False,
        'sms_attempted': False,
        **_email_transport_meta(),
        **_sms_transport_meta(),
    }

    email_enabled = bool(get_system_setting('send_credentials_email', True))
    if email_enabled and parent_email:
        delivery['email_attempted'] = True
        delivery['email_sent'] = bool(send_email(
            subject=subject,
            recipient_list=[parent_email],
            template_name='school/emails/parent_credentials_email.html',
            context=context,
        ))

    sms_enabled = bool(get_system_setting('send_credentials_sms', True))
    if sms_enabled and student.parent_phone:
        delivery['sms_attempted'] = True
        sms_lines = [
            f"Bitende Junior School {mode_label.lower()}:",
            f"Parent login phone: {student.parent_phone}",
        ]
        if parent_email:
            sms_lines.append(f"Parent login email: {parent_email}")
        sms_lines.append(
            f"Parent password: {parent_password}" if parent_password else "Parent password: unchanged"
        )
        if student_username:
            sms_lines.append(f"Student login: {student_username}")
            sms_lines.append(
                f"Student password: {student_password}" if student_password else "Student password: unchanged"
            )
        sms_lines.append("Reset password using the registered phone/email if forgotten.")
        sms_lines.append("Login: " + context['login_url'])
        try:
            delivery['sms_sent'] = bool(send_sms(student.parent_phone, " | ".join(sms_lines)))
        except Exception:
            delivery['sms_sent'] = False

    return context, delivery


def _send_staff_portal_bundle(
    request,
    *,
    display_name,
    role_label,
    username,
    password,
    email=None,
    phone=None,
    subject,
    mode_label,
):
    context = _build_staff_portal_bundle_context(
        request=request,
        display_name=display_name,
        role_label=role_label,
        username=username,
        password=password,
        email=email,
        phone=phone,
    )
    context['mode_label'] = mode_label
    delivery = {
        'email_sent': False,
        'sms_sent': False,
        'email_attempted': False,
        'sms_attempted': False,
        **_email_transport_meta(),
        **_sms_transport_meta(),
    }

    email_enabled = bool(get_system_setting('send_credentials_email', True))
    if email_enabled and email:
        delivery['email_attempted'] = True
        delivery['email_sent'] = bool(send_email(
            subject=subject,
            recipient_list=[email],
            template_name='school/emails/staff_credentials_email.html',
            context=context,
        ))

    sms_enabled = bool(get_system_setting('send_credentials_sms', True))
    if sms_enabled and phone:
        delivery['sms_attempted'] = True
        sms_lines = [
            f"Bitende Junior School {mode_label.lower()}:",
            f"Role: {role_label}",
            f"Username: {username}",
            f"Temporary password: {password}",
            f"Login: {context['login_url']}",
            "Change password after first login.",
            "Reset password using the registered phone/email if forgotten.",
        ]
        try:
            delivery['sms_sent'] = bool(send_sms(phone, " | ".join(sms_lines)))
        except Exception:
            delivery['sms_sent'] = False

    return context, delivery


def has_promotion_permission(user):
    try:
        r = user.profile.role
        return user.is_superuser or r == 'superadmin' or is_admin_role(r)
    except UserProfile.DoesNotExist:
        return user.is_superuser # Fallback for users without a profile


def has_term_management_permission(user):
    try:
        r = user.profile.role
        # Term management is reserved for super admin and the special admin roles.
        return user.is_superuser or r == 'superadmin' or is_admin_role(r)
    except UserProfile.DoesNotExist:
        return user.is_superuser # Fallback for users without a profile


def has_report_card_permission(user):
    try:
        r = user.profile.role
        return user.is_superuser or r == 'superadmin' or is_admin_role(r) or r in ['reception', 'teacher', 'parent', 'student']
    except UserProfile.DoesNotExist:
        return user.is_superuser


def has_grading_permission(user):
    try:
        r = user.profile.role
        return user.is_superuser or r in ['superadmin', 'director', 'headteacher', 'dos']
    except UserProfile.DoesNotExist:
        return user.is_superuser


def has_assessment_policy_permission(user):
    try:
        r = user.profile.role
        return user.is_superuser or r in ['superadmin', 'director', 'headteacher', 'dos']
    except UserProfile.DoesNotExist:
        return user.is_superuser


def _default_assessment_config():
    return {
        'selected_exam_type_ids': [],
        'weights': {},
        'promotion_threshold': 50,
        'remark_mode': 'grade_band',
    }


def _normalize_assessment_config(term, config):
    raw = config if isinstance(config, dict) else {}
    out = _default_assessment_config()
    exam_ids_raw = raw.get('selected_exam_type_ids') or []
    selected_ids = []
    if isinstance(exam_ids_raw, list):
        for item in exam_ids_raw:
            try:
                selected_ids.append(int(item))
            except Exception:
                continue
    selected_ids = list(dict.fromkeys(selected_ids))

    qs = ExamType.objects.filter(id__in=selected_ids, is_active=True)
    valid_ids = list(qs.values_list('id', flat=True))
    valid_id_set = set(valid_ids)

    weights_raw = raw.get('weights') or {}
    weights = {}
    if isinstance(weights_raw, dict):
        for key, value in weights_raw.items():
            try:
                exam_id = int(key)
                weight_value = float(value)
            except Exception:
                continue
            if exam_id in valid_id_set and weight_value >= 0:
                weights[str(exam_id)] = round(weight_value, 2)

    if not valid_ids:
        fallback = list(ExamType.objects.filter(is_active=True, exam_type__in=['midterm', 'endterm']).values_list('id', flat=True)[:2])
        if not fallback:
            fallback = list(ExamType.objects.filter(is_active=True).values_list('id', flat=True)[:3])
        valid_ids = fallback
        valid_id_set = set(valid_ids)
        if len(valid_ids) == 2:
            weights = {str(valid_ids[0]): 50.0, str(valid_ids[1]): 50.0}
        elif len(valid_ids) == 3:
            weights = {str(valid_ids[0]): 20.0, str(valid_ids[1]): 30.0, str(valid_ids[2]): 50.0}
        elif len(valid_ids) == 1:
            weights = {str(valid_ids[0]): 100.0}

    if valid_ids:
        missing = [exam_id for exam_id in valid_ids if str(exam_id) not in weights]
        if missing:
            remaining = max(0.0, 100.0 - sum(weights.values()))
            even_share = round((remaining / len(missing)) if missing else 0.0, 2)
            for exam_id in missing:
                weights[str(exam_id)] = even_share
        total_weight = sum(weights.values())
        if total_weight <= 0:
            even_share = round(100.0 / len(valid_ids), 2)
            weights = {str(exam_id): even_share for exam_id in valid_ids}
            total_weight = sum(weights.values())
        if total_weight and abs(total_weight - 100.0) > 0.01:
            factor = 100.0 / total_weight
            weights = {key: round(val * factor, 2) for key, val in weights.items()}
            total_weight = sum(weights.values())
            if valid_ids and abs(total_weight - 100.0) > 0.01:
                first_key = str(valid_ids[0])
                weights[first_key] = round(weights[first_key] + (100.0 - total_weight), 2)

    try:
        threshold = int(raw.get('promotion_threshold', 50))
    except Exception:
        threshold = 50
    threshold = max(0, min(100, threshold))

    remark_mode = str(raw.get('remark_mode') or 'grade_band').strip().lower()
    if remark_mode not in ['grade_band', 'average']:
        remark_mode = 'grade_band'

    out.update({
        'selected_exam_type_ids': valid_ids,
        'weights': weights,
        'promotion_threshold': threshold,
        'remark_mode': remark_mode,
    })
    return out


def _resolve_document_merge_targets(document, request):
    data = request.data if request.method != 'GET' else request.query_params
    audience = str(data.get('audience') or 'guardians').strip().lower() or 'guardians'
    if audience not in {'guardians', 'students'}:
        raise ValidationError('audience must be guardians or students.')

    student_id = str(data.get('student') or '').strip()
    class_id = str(data.get('school_class') or document.school_class_id or '').strip()
    qs = Student.objects.select_related('current_class').all().order_by('current_class__level', 'section', 'student_id')

    if student_id.isdigit():
        targets = list(qs.filter(id=int(student_id))[:1])
    elif class_id.isdigit():
        targets = list(qs.filter(current_class_id=int(class_id))[:250])
    else:
        targets = []

    return targets, audience


def _role_matches_library_scope(role: str, scope: str) -> bool:
    scope = (scope or 'all').strip().lower()
    role = (role or '').strip().lower()
    if scope == 'all':
        return True
    if scope == 'admin':
        return role in ['superadmin', 'admin', 'headteacher', 'deputy', 'dos']
    return role == scope


def _header_block_for_preset(preset: str, school_name: str) -> str:
    p = (preset or 'standard').strip().lower()
    if p == 'finance':
        return f"<div><strong>{school_name} - Finance Office</strong></div><div>Official Finance Communication</div><hr>"
    if p == 'academic':
        return f"<div><strong>{school_name} - Academic Office</strong></div><div>Official Academic Communication</div><hr>"
    if p == 'minimal':
        return f"<div><strong>{school_name}</strong></div>"
    return f"<div><strong>{school_name}</strong></div><div>Official School Communication</div><hr>"


def _footer_block_for_preset(preset: str, school_name: str) -> str:
    p = (preset or 'standard').strip().lower()
    if p == 'finance':
        return f"<hr><div>Issued by Finance Office, {school_name}</div>"
    if p == 'academic':
        return f"<hr><div>Issued by Academic Office, {school_name}</div>"
    if p == 'minimal':
        return f"<div>{school_name}</div>"
    return f"<hr><div>{school_name} | For support contact the school office.</div>"


def _compose_document_body(document, mapping, rendered_body_template):
    school_name = mapping.get('school_name') or 'Bitende Junior School'
    body_html = sanitize_rich_text_html(rendered_body_template)
    header = _header_block_for_preset(getattr(document, 'header_preset', 'standard'), school_name)
    footer = _footer_block_for_preset(getattr(document, 'footer_preset', 'standard'), school_name)
    signature = ''
    if getattr(document, 'include_signature_block', False):
        signature = (
            "<div style=\"margin-top:24px\"><div>Signature: _________________________</div>"
            "<div>Name: _____________________________</div></div>"
        )
    stamp = ''
    if getattr(document, 'include_school_stamp', False):
        stamp = "<div style=\"margin-top:16px\">[SCHOOL STAMP]</div>"
    merged = f"{header}<div style=\"margin-top:10px\">{body_html}</div>{signature}{stamp}{footer}"
    return sanitize_rich_text_html(merged)


def _student_document_merge_context(student, request, audience='guardians'):
    guardian = _guardian_contacts_for_student(student)
    active_term = _current_term()
    branding = get_system_setting('school_branding', {}) or {}
    class_level = getattr(getattr(student, 'current_class', None), 'level', '') or ''
    section = (getattr(student, 'section', None) or '').strip()
    class_label = f"{class_level}{section}" if class_level or section else ''
    recipient_name = guardian['parent_name'] if audience == 'guardians' else f"{student.first_name} {student.last_name}".strip()
    recipient_email = guardian['parent_email'] if audience == 'guardians' else ''
    recipient_phone = guardian['parent_phone'] if audience == 'guardians' else ''
    return {
        'school_name': branding.get('school_name', 'Bitende Junior School') if isinstance(branding, dict) else 'Bitende Junior School',
        'today': timezone.localdate().isoformat(),
        'current_date': timezone.localdate().isoformat(),
        'student_name': f"{student.first_name} {student.last_name}".strip(),
        'student_first_name': student.first_name or '',
        'student_last_name': student.last_name or '',
        'student_id': student.student_id or '',
        'class_level': class_level,
        'section': section,
        'class_label': class_label,
        'parent_name': guardian['parent_name'] or '',
        'parent_phone': guardian['parent_phone'] or '',
        'parent_email': guardian['parent_email'] or '',
        'recipient_name': recipient_name or '',
        'recipient_email': recipient_email or '',
        'recipient_phone': recipient_phone or '',
        'district': getattr(student, 'district', '') or '',
        'gender': getattr(student, 'gender', '') or '',
        'religion': getattr(student, 'religion', '') or '',
        'home_address': getattr(student, 'home_address', '') or '',
        'login_url': request.build_absolute_uri('/'),
        'term_number': getattr(active_term, 'term_number', '') or '',
        'academic_year': getattr(active_term, 'academic_year', '') or '',
    }


def _render_document_merge(document, student, request, audience='guardians'):
    branding = get_system_setting('school_branding', {}) or {}
    school_name = branding.get('school_name') if isinstance(branding, dict) else None
    mapping = _student_document_merge_context(student, request, audience=audience)
    if school_name:
        mapping['school_name'] = school_name
    rendered_title = _safe_format_template(document.title, mapping)
    rendered_body_template = _safe_format_template(document.body, mapping)
    rendered_body_html = _compose_document_body(document, mapping, rendered_body_template)
    rendered_body_text = rich_text_to_plain_text(rendered_body_html or rendered_body_template)
    return {
        'title': rendered_title,
        'body': rendered_body_html or rendered_body_text,
        'body_html': rendered_body_html,
        'body_text': rendered_body_text,
        'student_id': student.student_id,
        'student_name': mapping['student_name'],
        'recipient_name': mapping['recipient_name'],
        'recipient_email': mapping['recipient_email'],
        'recipient_phone': mapping['recipient_phone'],
        'recipient_contact': mapping['recipient_email'] or mapping['recipient_phone'] or '',
        'class_label': mapping['class_label'],
        'date_label': mapping['today'],
        'audience': audience,
    }


def _parse_schedule_datetime(raw_value):
    value = str(raw_value or '').strip()
    if not value:
        return timezone.now()
    dt = parse_datetime(value)
    if not dt:
        raise ValidationError('Invalid scheduled datetime format. Use ISO format.')
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _ack_url(request, token, event_name):
    base = request.build_absolute_uri('/').rstrip('/')
    return f"{base}/api/communication-deliveries/acknowledge/?token={token}&event={event_name}"


def _relative_media_path_from_url(file_url):
    value = str(file_url or '').strip()
    if not value:
        return None
    media_url = str(getattr(settings, 'MEDIA_URL', '/media/') or '/media/').strip()
    if '://' in value:
        return None
    if value.startswith(media_url):
        rel = value[len(media_url):]
    else:
        rel = value.lstrip('/')
    rel = rel.strip().replace('\\', '/').lstrip('/')
    if not rel or '..' in rel.split('/'):
        return None
    return rel


def _apply_uploaded_media_to_field(instance, field_name, file_url):
    rel = _relative_media_path_from_url(file_url)
    if file_url is not None and str(file_url).strip() == '':
        getattr(instance, field_name).delete(save=False)
        setattr(instance, field_name, None)
        instance.save(update_fields=[field_name])
        return None
    if not rel:
        return None
    if not default_storage.exists(rel):
        raise ValidationError('Uploaded file could not be found. Please upload it again.')
    field = getattr(instance, field_name)
    field.name = rel
    instance.save(update_fields=[field_name])
    return rel


def _validate_upload_filename(name):
    raw = str(name or '').strip()
    if not raw:
        raise ValidationError('Uploaded file must have a name.')
    if len(raw) > 180:
        raise ValidationError('Uploaded file name is too long.')
    if re.search(r'[\x00-\x1f<>:"|?*]', raw):
        raise ValidationError('Uploaded file name contains invalid characters.')
    return raw


def _raise_upload_validation_error(message):
    raise ValidationError(message)


def _validate_image_upload_bytes(file_name, payload):
    if not payload:
        _raise_upload_validation_error('Uploaded image is empty.')
    if payload[:2] == b'MZ':
        _raise_upload_validation_error('Executable files are not allowed.')
    fmt = ''
    try:
        with Image.open(io.BytesIO(payload)) as img:
            img.verify()
        with Image.open(io.BytesIO(payload)) as img:
            fmt = (img.format or '').upper()
    except (UnidentifiedImageError, OSError):
        _raise_upload_validation_error('The uploaded image could not be verified.')
    allowed_formats = {'JPEG', 'PNG', 'WEBP', 'GIF'}
    if fmt not in allowed_formats:
        _raise_upload_validation_error('Only JPG, PNG, WEBP, or GIF images are allowed.')
    return fmt.lower()


def _validate_document_upload_bytes(file_name, payload, ext):
    if not payload:
        _raise_upload_validation_error('Uploaded document is empty.')
    if payload[:2] == b'MZ':
        _raise_upload_validation_error('Executable files are not allowed.')

    ext = str(ext or '').lower()
    if ext == 'pdf':
        if not payload.startswith(b'%PDF'):
            _raise_upload_validation_error('The PDF file signature is invalid.')
        return 'pdf'
    if ext == 'docx':
        names = set()
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            _raise_upload_validation_error('The DOCX file is corrupted or invalid.')
        if 'word/document.xml' not in names:
            _raise_upload_validation_error('The DOCX file structure is invalid.')
        return 'docx'
    if ext == 'doc':
        if payload[:8] != b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
            _raise_upload_validation_error('The DOC file signature is invalid.')
        return 'doc'
    _raise_upload_validation_error('Unsupported document type.')


def _storage_name_for_upload(prefix, file_name, safe_ext):
    folder = f"{prefix}/{timezone.now().strftime('%Y%m%d')}"
    return f"{folder}/{uuid.uuid4().hex}.{safe_ext}"


def _attempt_delivery(delivery, request, *, force=False):
    campaign = delivery.campaign
    now = timezone.now()
    if not force and delivery.status == 'retry_pending' and delivery.next_attempt_at and delivery.next_attempt_at > now:
        return False

    recipient = delivery.recipient_email if delivery.channel == 'email' else delivery.recipient_phone
    if not recipient:
        delivery.status = 'skipped'
        delivery.last_error = 'Missing recipient contact.'
        delivery.last_attempt_at = now
        delivery.save(update_fields=['status', 'last_error', 'last_attempt_at', 'updated_at'])
        return False

    delivery.attempt_count = int(delivery.attempt_count or 0) + 1
    delivery.last_attempt_at = now
    ok = False
    err = None
    try:
        if delivery.channel == 'email':
            open_url = _ack_url(request, delivery.ack_token, 'opened')
            confirm_url = _ack_url(request, delivery.ack_token, 'confirmed')
            reply_url = _ack_url(request, delivery.ack_token, 'replied')
            ok = bool(send_email(
                subject=delivery.message_subject or campaign.document.title,
                recipient_list=[recipient],
                template_name='school/emails/communication_email.html',
                context={
                    'title': delivery.message_subject or campaign.document.title,
                    'recipient_name': delivery.recipient_name or 'Parent/Guardian',
                    'student_name': f"{getattr(delivery.student, 'first_name', '')} {getattr(delivery.student, 'last_name', '')}".strip(),
                    'student_id': getattr(delivery.student, 'student_id', ''),
                    'class_label': getattr(getattr(delivery.student, 'current_class', None), 'level', ''),
                    'body_html': delivery.message_body,
                    'body': rich_text_to_plain_text(delivery.message_body),
                    'open_url': open_url,
                    'confirm_url': confirm_url,
                    'reply_url': reply_url,
                },
            ))
        else:
            confirm_url = _ack_url(request, delivery.ack_token, 'confirmed')
            text = rich_text_to_plain_text(delivery.message_body)
            ok = bool(send_sms(recipient, f"{delivery.message_subject or campaign.document.title} | {text} | Confirm: {confirm_url}"))
    except Exception as exc:
        ok = False
        err = str(exc)

    if ok:
        delivery.status = 'sent'
        delivery.sent_at = timezone.now()
        delivery.last_error = None
        delivery.next_attempt_at = None
    else:
        if delivery.attempt_count <= int(campaign.retry_limit or 0):
            delivery.status = 'retry_pending'
            delivery.next_attempt_at = timezone.now() + timedelta(minutes=int(campaign.retry_delay_minutes or 30))
            delivery.last_error = err or 'Send failed. Will retry.'
        else:
            delivery.status = 'failed'
            delivery.next_attempt_at = None
            delivery.last_error = err or 'Send failed.'
    delivery.save(update_fields=[
        'attempt_count', 'last_attempt_at', 'status', 'sent_at',
        'last_error', 'next_attempt_at', 'updated_at'
    ])
    return ok


def _seed_campaign_deliveries(campaign, document, targets, request, audience='guardians'):
    created = 0
    for student in targets:
        rendered = _render_document_merge(document, student, request, audience=audience)
        delivery = CommunicationDelivery.objects.create(
            campaign=campaign,
            student=student,
            recipient_name=rendered.get('recipient_name') or None,
            recipient_email=rendered.get('recipient_email') or None,
            recipient_phone=rendered.get('recipient_phone') or None,
            channel=campaign.channel,
            message_subject=rendered.get('title'),
            message_body=rendered.get('body_html') or rendered.get('body_text') or rendered.get('body'),
            status='pending',
        )
        recipient = delivery.recipient_email if campaign.channel == 'email' else delivery.recipient_phone
        if not recipient:
            delivery.status = 'skipped'
            delivery.last_error = 'No recipient contact found.'
            delivery.save(update_fields=['status', 'last_error', 'updated_at'])
        created += 1
    return created


def _refresh_campaign_summary(campaign):
    qs = campaign.deliveries.all()
    sent_like = qs.filter(status__in=['sent', 'opened', 'confirmed', 'replied']).count()
    failed = qs.filter(status='failed').count()
    skipped = qs.filter(status='skipped').count()
    pending = qs.filter(status__in=['pending', 'retry_pending']).count()
    campaign.sent_count = sent_like
    campaign.failed_count = failed
    campaign.skipped_count = skipped
    campaign.last_run_at = timezone.now()
    if pending > 0:
        campaign.status = 'scheduled'
        campaign.finished_at = None
    else:
        campaign.finished_at = timezone.now()
        campaign.status = 'partially_failed' if failed > 0 else 'completed'
    campaign.save(update_fields=[
        'sent_count', 'failed_count', 'skipped_count', 'status',
        'last_run_at', 'finished_at', 'updated_at'
    ])


def _run_campaign(campaign, request, actor=None):
    now = timezone.now()
    campaign.status = 'running'
    if not campaign.started_at:
        campaign.started_at = now
    campaign.last_run_at = now
    campaign.save(update_fields=['status', 'started_at', 'last_run_at', 'updated_at'])

    deliveries = campaign.deliveries.filter(status__in=['pending', 'retry_pending']).order_by('id')
    for delivery in deliveries:
        _attempt_delivery(delivery, request)

    _refresh_campaign_summary(campaign)
    if actor:
        SecurityAuditLog.objects.create(
            user=actor,
            event_type='CAMPAIGN_RUN',
            ip_address=get_client_ip(request),
            details=f'Campaign {campaign.id} executed. status={campaign.status}, sent={campaign.sent_count}, failed={campaign.failed_count}, skipped={campaign.skipped_count}.',
        )


class SimpleFilterMixin:
    """Minimal in-ORM filtering for ?field=value params.
    django-filter is not installed, so filterset_fields/search_fields were
    silently ignored; this mixin makes those declared filters actually work
    (exact matches, icontains search via ?q=).
    """
    simple_filters = []
    search_fields = []

    @staticmethod
    def _coerce_filter_value(model, field_name, raw_value):
        """Coerce ?field=value strings to the model field's type.

        Boolean fields are the common trap: clients send ?is_active=true and
        qs.filter(is_active='true') raises ValueError/ValidationError. Same for
        integer fields sent as strings they cannot parse cleanly.
        """
        try:
            field = model._meta.get_field(field_name)
        except Exception:
            return raw_value
        try:
            from django.db.models import BooleanField, IntegerField, FloatField, DecimalField
        except Exception:
            return raw_value
        sval = str(raw_value).strip()
        if isinstance(field, BooleanField):
            return sval.lower() in ('1', 'true', 't', 'yes', 'y', 'on')
        if isinstance(field, (IntegerField, FloatField, DecimalField)):
            try:
                return field.to_python(sval)
            except Exception:
                return raw_value
        return raw_value

    def get_queryset(self):
        qs = super().get_queryset()
        params = self.request.query_params
        for f in self.simple_filters:
            v = (params.get(f) or '').strip()
            if v:
                v = self._coerce_filter_value(qs.model, f, v)
                try:
                    qs = qs.filter(**{f: v})
                except (ValueError, TypeError) as e:
                    raise DRFValidationError({f: f'Invalid value for filter {f}: {e}'})
                except Exception as e:
                    # django.core.exceptions.ValidationError / FieldError land here too
                    if 'ValidationError' in type(e).__name__ or 'FieldError' in type(e).__name__:
                        raise DRFValidationError({f: f'Invalid value for filter {f}.'})
                    raise
        q = (params.get('q') or params.get('search') or '').strip()
        if q and self.search_fields:
            cond = Q()
            for f in self.search_fields:
                cond |= Q(**{f + '__icontains': q})
            qs = qs.filter(cond)
        return qs


