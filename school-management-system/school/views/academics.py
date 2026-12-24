"""Bitende SMS viewsets: academics (split from the former monolithic views.py)."""
from .common import *  # noqa: F401,F403  (helpers, constants, permission classes)
from .common import (  # explicit imports for names used below
    ADMIN_ROLES,
    CanManageGrading,
    CanManagePromotions,
    CanManageReportCards,
    CanManageTerms,
    IsSuperUser,
    SimpleFilterMixin,
    _current_term,
    _exact_term_for_date,
    _guardian_emails_for_student,
    _normalize_assessment_config,
    _parse_schedule_datetime,
    _refresh_campaign_summary,
    _render_document_merge,
    _require_active_term_target,
    _resolve_document_merge_targets,
    _role_matches_library_scope,
    _run_campaign,
    _seed_campaign_deliveries,
    _serialize_term_calendar,
    _students_for_parent_user,
    _sync_public_holiday_events,
    _sync_term_calendar_events,
    _term_attendance_percentage,
    _term_overlaps_existing,
    _truthy,
    get_client_ip,
    get_role,
    get_student_scope,
    get_teacher_scope,
    has_assessment_policy_permission,
    index,
    is_admin_role,
    logger,
    notify_roles,
)

__all__ = ['AcademicCalendarEventViewSet', 'AcademicTermViewSet', 'AttendanceViewSet', 'DocumentDraftViewSet', 'ExamPaperViewSet', 'ExamTypeViewSet', 'GradingScaleViewSet', 'MarkViewSet', 'PromotionViewSet', 'ReportCardViewSet', 'TeacherAttendanceViewSet', 'TimetableViewSet']


class MarkViewSet(viewsets.ModelViewSet):
    queryset = Mark.objects.all()
    serializer_class = MarkSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role in ['reception', 'teacher']:
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)

        # Optional filters (helpful for teacher dashboards).
        year_q = (self.request.query_params.get('year') or '').strip()
        term_q = (self.request.query_params.get('term') or '').strip()
        subj_q = (self.request.query_params.get('subject') or '').strip()
        student_q = (self.request.query_params.get('student') or '').strip()
        exam_type_q = (self.request.query_params.get('exam_type') or '').strip()
        if year_q.isdigit():
            qs = qs.filter(year=int(year_q))
        if term_q.isdigit():
            qs = qs.filter(term=int(term_q))
        if subj_q:
            qs = qs.filter(subject__iexact=subj_q)
        if student_q.isdigit():
            qs = qs.filter(student_id=int(student_q))
        if exam_type_q.isdigit():
            qs = qs.filter(exam_type_id=int(exam_type_q))

        if role == 'teacher':
            try:
                teacher = self.request.user.teacher_profile
            except Exception:
                return qs.none()
            return qs.filter(teacher=teacher)
        if role == 'student':
            # SECURITY: students may only see their own marks.
            own_student, _, _ = get_student_scope(self.request.user)
            if not own_student:
                return qs.none()
            return qs.filter(student=own_student)
        if role == 'parent':
            # SECURITY: parents may only see marks of their linked children.
            linked = _students_for_parent_user(self.request.user)
            if linked is None:
                return qs.none()
            return qs.filter(student__in=linked)
        return qs

    def _mark_scoped_for_teacher(self, instance):
        """Teachers may only manage marks they created."""
        role = get_role(self.request.user)
        if role == 'teacher':
            try:
                teacher = self.request.user.teacher_profile
            except Exception:
                raise PermissionDenied('Teacher profile not found.')
            if instance.teacher_id != teacher.id:
                raise PermissionDenied('You can only manage marks you created.')
        return instance

    def perform_update(self, serializer):
        instance = self.get_object()
        self._mark_scoped_for_teacher(instance)
        role = get_role(self.request.user)
        if role == 'teacher':
            # SECURITY: grade-tampering guard - a mark cannot be re-pointed to
            # another student/subject/term/year/exam type via update.
            vd = serializer.validated_data
            if 'student' in vd and vd['student'].id != instance.student_id:
                raise PermissionDenied('Marks cannot be reassigned to another student.')
            if 'subject' in vd and str(vd['subject'] or '').strip().lower() != str(instance.subject or '').strip().lower():
                raise PermissionDenied('Marks cannot be moved to another subject.')
            if 'term' in vd and int(vd['term']) != instance.term:
                raise PermissionDenied('Marks cannot be moved to another term.')
            if 'year' in vd and int(vd['year']) != instance.year:
                raise PermissionDenied('Marks cannot be moved to another year.')
            if 'exam_type' in vd and vd['exam_type'] and vd['exam_type'].id != instance.exam_type_id:
                raise PermissionDenied('Marks cannot be moved to another exam type.')
        exam_type = serializer.validated_data.get('exam_type')
        if exam_type and not getattr(exam_type, 'is_active', False):
            raise DRFValidationError({'exam_type': 'Selected exam type is inactive.'})
        serializer.save()

    def perform_destroy(self, instance):
        self._mark_scoped_for_teacher(instance)
        instance.delete()

    def perform_create(self, serializer):
        role = get_role(self.request.user)
        if role == 'teacher':
            try:
                teacher = self.request.user.teacher_profile
            except Exception:
                raise PermissionDenied('Teacher profile not found.')

            student = serializer.validated_data.get('student')
            lvl, sec = get_teacher_scope(self.request.user)
            if not student or not lvl or not sec or not student.current_class or student.current_class.level != lvl or student.section != sec:
                raise PermissionDenied('Cannot enter marks for students outside your class.')

            # Term marks locking (DOS/special admin). If locked, teachers cannot write marks.
            try:
                year = int(serializer.validated_data.get('year'))
                term = int(serializer.validated_data.get('term'))
                _require_active_term_target(year, term)
                if AcademicTerm.objects.filter(academic_year=year, term_number=term, marks_locked=True).exists():
                    raise PermissionDenied(f'Marks are locked for Term {term} - {year}.')
            except PermissionDenied:
                raise
            except DRFValidationError:
                raise
            except Exception:
                pass

            exam_type = serializer.validated_data.get('exam_type')
            if exam_type and not getattr(exam_type, 'is_active', False):
                raise DRFValidationError({'exam_type': 'Selected exam type is inactive.'})
            serializer.save(teacher=teacher)
            return

        exam_type = serializer.validated_data.get('exam_type')
        if exam_type and not getattr(exam_type, 'is_active', False):
            raise DRFValidationError({'exam_type': 'Selected exam type is inactive.'})
        serializer.save()

    @action(detail=False, methods=['post'], url_path='bulk-upsert', permission_classes=[permissions.IsAuthenticated])
    def bulk_upsert(self, request):
        """
        Teacher/staff: bulk upsert marks for a class.
        Payload:
          {
            "year": 2026,
            "term": 1,
            "subject": "Mathematics",
            "items": [{"student": 123, "score": 78, "remarks": "Good"}, ...]
          }
        """
        role = get_role(request.user)
        if role not in ['superadmin', 'teacher'] and not is_admin_role(role) and role not in ['reception', 'dos', 'headteacher', 'deputy']:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        data = request.data or {}
        year = data.get('year')
        term = data.get('term')
        subject = (data.get('subject') or '').strip()
        exam_type_id = data.get('exam_type')
        items = data.get('items') or []
        if not (str(year).isdigit() and str(term).isdigit() and subject and isinstance(items, list)):
            return Response({'detail': 'year, term, subject, and items[] are required.'}, status=status.HTTP_400_BAD_REQUEST)
        year = int(year)
        term = int(term)
        if term not in [1, 2, 3]:
            return Response({'detail': 'term must be 1..3.'}, status=status.HTTP_400_BAD_REQUEST)
        _require_active_term_target(year, term)

        if AcademicTerm.objects.filter(academic_year=year, term_number=term, marks_locked=True).exists():
            return Response({'detail': f'Marks are locked for Term {term} - {year}.'}, status=status.HTTP_400_BAD_REQUEST)

        exam_type = None
        if str(exam_type_id).strip():
            if not str(exam_type_id).isdigit():
                return Response({'detail': 'exam_type must be a valid exam type id.'}, status=status.HTTP_400_BAD_REQUEST)
            exam_type = ExamType.objects.filter(id=int(exam_type_id), is_active=True).first()
            if exam_type is None:
                return Response({'detail': 'Selected exam type was not found or is inactive.'}, status=status.HTTP_400_BAD_REQUEST)

        teacher = None
        lvl = sec = None
        if role == 'teacher':
            try:
                teacher = request.user.teacher_profile
            except Exception:
                return Response({'detail': 'Teacher profile not found.'}, status=status.HTTP_400_BAD_REQUEST)
            lvl, sec = get_teacher_scope(request.user)
            if not lvl or not sec:
                return Response({'detail': 'Teacher class/section not assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        saved = 0
        with transaction.atomic():
            for it in items:
                try:
                    sid = int(it.get('student'))
                except Exception:
                    continue
                try:
                    score = int(it.get('score'))
                    if score < 0 or score > 100:
                        continue
                except Exception:
                    continue
                remarks = (it.get('remarks') or '').strip() or None

                stu = Student.objects.select_related('current_class').filter(id=sid).first()
                if not stu:
                    continue
                if role == 'teacher':
                    if not stu.current_class or stu.current_class.level != lvl or (stu.section or '').strip() != (sec or '').strip():
                        continue

                # Upsert by teacher+student+subject+term+year (delete dupes if any).
                base_q = Mark.objects.filter(student_id=sid, subject__iexact=subject, term=term, year=year)
                if exam_type is None:
                    base_q = base_q.filter(exam_type__isnull=True)
                else:
                    base_q = base_q.filter(exam_type=exam_type)
                if teacher is not None:
                    base_q = base_q.filter(teacher=teacher)
                existing = list(base_q.order_by('id')[:5])
                if existing:
                    m = existing[0]
                    m.score = score
                    m.remarks = remarks
                    m.exam_type = exam_type
                    if teacher is not None and m.teacher_id is None:
                        m.teacher = teacher
                    m.save(update_fields=['score', 'remarks', 'exam_type', 'teacher'])
                    if len(existing) > 1:
                        Mark.objects.filter(id__in=[x.id for x in existing[1:]]).delete()
                else:
                    Mark.objects.create(
                        student_id=sid,
                        subject=subject,
                        score=score,
                        term=term,
                        year=year,
                        exam_type=exam_type,
                        teacher=teacher,
                        remarks=remarks,
                    )
                saved += 1

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='MARKS_BULK_UPSERT',
            ip_address=get_client_ip(request),
            details=f'Bulk upsert marks subject={subject} exam_type={getattr(exam_type, "name", "term-average")} term={term}/{year} items={len(items)} saved={saved}.',
        )
        return Response({'saved': saved})


class AttendanceViewSet(viewsets.ModelViewSet):
    queryset = Attendance.objects.select_related('student').all()
    serializer_class = AttendanceSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role in ['reception', 'teacher']:
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        include_archived = _truthy(self.request.query_params.get('include_archived'))

        if not include_archived:
            qs = qs.filter(is_archived=False)

        # Optional date filter for dashboards.
        d = (self.request.query_params.get('date') or '').strip()
        if d:
            try:
                qs = qs.filter(date=date.fromisoformat(d))
            except Exception:
                pass
        year_q = (self.request.query_params.get('year') or '').strip()
        term_q = (self.request.query_params.get('term') or '').strip()
        if year_q.isdigit():
            qs = qs.filter(academic_year=int(year_q))
        if term_q.isdigit():
            qs = qs.filter(term_number=int(term_q))

        if role == 'teacher':
            lvl, sec = get_teacher_scope(self.request.user)
            if not lvl or not sec:
                return qs.none()
            return qs.filter(student__current_class__level=lvl, student__section=sec)
        if role == 'student':
            # SECURITY: students may only see their own attendance rows.
            own_student, _, _ = get_student_scope(self.request.user)
            if not own_student:
                return qs.none()
            return qs.filter(student=own_student)
        if role == 'parent':
            # SECURITY: parents may only see attendance of their linked children.
            linked = _students_for_parent_user(self.request.user)
            if linked is None:
                return qs.none()
            return qs.filter(student__in=linked)
        return qs

    def perform_create(self, serializer):
        marked_date = serializer.validated_data.get('date') or timezone.localdate()
        term = _exact_term_for_date(marked_date)
        if not term or term.is_archived:
            raise DRFValidationError({'date': 'Attendance can only be recorded for a live configured term date.'})
        serializer.save(
            marked_by=self.request.user,
            academic_year=(term.academic_year if term else None),
            term_number=(term.term_number if term else None),
            is_archived=(bool(term.is_archived) if term else False),
        )

    @action(detail=False, methods=['post'], url_path='bulk-upsert', permission_classes=[permissions.IsAuthenticated])
    def bulk_upsert(self, request):
        """
        Teacher/staff: bulk upsert student attendance for a date.
        Payload:
          { "date": "2026-03-15", "items": [{"student": 1, "status": "present"}, ...] }
        """
        role = get_role(request.user)
        if role not in ['superadmin', 'teacher'] and not is_admin_role(role) and role not in ['reception', 'dos', 'headteacher', 'deputy']:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        data = request.data or {}
        d_raw = data.get('date')
        items = data.get('items') or []
        try:
            d = date.fromisoformat(str(d_raw)) if d_raw else timezone.localdate()
        except Exception:
            return Response({'detail': 'Invalid date.'}, status=status.HTTP_400_BAD_REQUEST)
        att_term = _exact_term_for_date(d)
        if not att_term or att_term.is_archived:
            return Response({'detail': 'Attendance can only be recorded for a live configured term date.'}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(items, list) or not items:
            return Response({'detail': 'items[] is required.'}, status=status.HTTP_400_BAD_REQUEST)

        lvl = sec = None
        if role == 'teacher':
            lvl, sec = get_teacher_scope(request.user)
            if not lvl or not sec:
                return Response({'detail': 'Teacher class/section not assigned.'}, status=status.HTTP_400_BAD_REQUEST)

        saved = 0
        with transaction.atomic():
            for it in items:
                try:
                    sid = int(it.get('student'))
                except Exception:
                    continue
                status_v = (it.get('status') or 'present').strip().lower()
                if status_v not in ['present', 'absent', 'late', 'excused']:
                    status_v = 'present'

                stu = Student.objects.select_related('current_class').filter(id=sid).first()
                if not stu:
                    continue
                if role == 'teacher':
                    if not stu.current_class or stu.current_class.level != lvl or (stu.section or '').strip() != (sec or '').strip():
                        continue

                # Enforce uniqueness by (student,date) in application layer.
                existing = list(Attendance.objects.filter(student_id=sid, date=d).order_by('id')[:5])
                if existing:
                    a = existing[0]
                    a.status = status_v
                    a.marked_by = request.user
                    a.academic_year = att_term.academic_year if att_term else a.academic_year
                    a.term_number = att_term.term_number if att_term else a.term_number
                    a.is_archived = bool(att_term.is_archived) if att_term else a.is_archived
                    a.save(update_fields=['status', 'marked_by', 'academic_year', 'term_number', 'is_archived'])
                    if len(existing) > 1:
                        Attendance.objects.filter(id__in=[x.id for x in existing[1:]]).delete()
                else:
                    Attendance.objects.create(
                        student_id=sid,
                        date=d,
                        status=status_v,
                        marked_by=request.user,
                        academic_year=(att_term.academic_year if att_term else None),
                        term_number=(att_term.term_number if att_term else None),
                        is_archived=(bool(att_term.is_archived) if att_term else False),
                    )
                saved += 1

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='STUDENT_ATTENDANCE_BULK_UPSERT',
            ip_address=get_client_ip(request),
            details=f'Bulk upsert student attendance date={d.isoformat()} items={len(items)} saved={saved}.',
        )
        return Response({'saved': saved, 'date': d.isoformat()})


class TeacherAttendanceViewSet(viewsets.ModelViewSet):
    queryset = TeacherAttendance.objects.select_related('teacher').all()
    serializer_class = TeacherAttendanceSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        if self.action == 'qr_scan':
            # Teachers scan the QR to mark their own attendance; the action itself
            # enforces that only a teacher profile can consume a token.
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role == 'reception':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)

        # Optional date filter for all roles.
        d = (self.request.query_params.get('date') or '').strip()
        if d:
            try:
                qs = qs.filter(date=date.fromisoformat(d))
            except Exception:
                pass

        if role == 'teacher':
            try:
                t = self.request.user.teacher_profile
            except Exception:
                return qs.none()
            return qs.filter(teacher=t)

        return qs

    def perform_create(self, serializer):
        # Ensure method defaults to manual for human marking.
        serializer.save(marked_by=self.request.user, method=(serializer.validated_data.get('method') or 'manual'))

    @action(detail=False, methods=['get'], url_path='for-date')
    def for_date(self, request):
        """
        Reception/Admin helper: returns a full teacher list for a given date,
        including existing attendance or a default "not marked" record shape.
        """
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        d = (request.query_params.get('date') or '').strip()
        try:
            target_date = date.fromisoformat(d) if d else timezone.localdate()
        except Exception:
            return Response({'detail': 'Invalid date (use YYYY-MM-DD).'}, status=status.HTTP_400_BAD_REQUEST)

        teachers = Teacher.objects.all().order_by('first_name', 'last_name')
        existing = {a.teacher_id: a for a in TeacherAttendance.objects.filter(date=target_date)}

        out = []
        for t in teachers:
            a = existing.get(t.id)
            if a:
                out.append(TeacherAttendanceSerializer(a).data)
            else:
                out.append({
                    'id': None,
                    'teacher': t.id,
                    'teacher_name': f"{t.first_name} {t.last_name}".strip(),
                    'date': target_date.isoformat(),
                    'status': 'absent',  # default until marked
                    'method': 'manual',
                    'notes': '',
                })
        return Response(out)

    @action(detail=False, methods=['post'], url_path='upsert-bulk')
    def upsert_bulk(self, request):
        """
        Reception/Admin: bulk upsert entries.
        Payload: { items: [{teacher, date, status, notes?}, ...] }
        """
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        items = (request.data or {}).get('items', [])
        if not isinstance(items, list) or not items:
            return Response({'detail': 'items must be a non-empty list.'}, status=status.HTTP_400_BAD_REQUEST)

        saved = 0
        with transaction.atomic():
            for it in items:
                try:
                    tid = int(it.get('teacher'))
                    d = date.fromisoformat(str(it.get('date')))
                except Exception:
                    continue
                status_v = (it.get('status') or 'present').strip().lower()
                notes = (it.get('notes') or '').strip() or None

                obj, _ = TeacherAttendance.objects.update_or_create(
                    teacher_id=tid,
                    date=d,
                    defaults={
                        'status': status_v,
                        'method': 'manual',
                        'marked_by': request.user,
                        'notes': notes,
                    }
                )
                saved += 1 if obj else 0

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TEACHER_ATTENDANCE_BULK_UPSERT',
            ip_address=get_client_ip(request),
            details=f'Bulk upsert teacher attendance items={len(items)} saved={saved}.',
        )
        return Response({'saved': saved})

    @action(detail=False, methods=['post'], url_path='qr/generate')
    def qr_generate(self, request):
        """
        Reception/Admin: create a QR token and return a QR image for scanning.
        Teachers must be authenticated; scanning marks THEIR attendance for that date.
        """
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        d = (request.data or {}).get('date')
        try:
            expires_minutes = int(float((request.data or {}).get('expires_minutes') or 180))
        except Exception:
            expires_minutes = 180
        try:
            target_date = date.fromisoformat(str(d)) if d else timezone.localdate()
        except Exception:
            return Response({'detail': 'Invalid date.'}, status=status.HTTP_400_BAD_REQUEST)

        expires_at = timezone.now() + timedelta(minutes=max(10, min(expires_minutes, 24 * 60)))
        tok = TeacherAttendanceQRToken.objects.create(date=target_date, expires_at=expires_at, created_by=request.user)

        scan_url = request.build_absolute_uri('/') + f'?teacher_qr={tok.token}'
        img = qrcode.make(scan_url)
        buf = io.BytesIO()
        img.save(buf, 'PNG')
        b64 = base64.b64encode(buf.getvalue()).decode('ascii')

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TEACHER_ATTENDANCE_QR_GENERATED',
            ip_address=get_client_ip(request),
            details=f'Generated teacher attendance QR for date={target_date} exp={expires_at.isoformat()}.',
        )

        return Response({
            'token': str(tok.token),
            'date': target_date.isoformat(),
            'expires_at': expires_at.isoformat(),
            'scan_url': scan_url,
            'qr_png_base64': b64,
        })

    @action(detail=False, methods=['post'], url_path='qr/scan', permission_classes=[permissions.IsAuthenticated])
    def qr_scan(self, request):
        """
        Teacher-only: scan a token to mark attendance.
        Payload: { token: 'uuid' }
        """
        if get_role(request.user) != 'teacher':
            return Response({'detail': 'Only teachers can scan this QR.'}, status=status.HTTP_403_FORBIDDEN)

        token = (request.data or {}).get('token')
        if not token:
            return Response({'detail': 'token is required.'}, status=status.HTTP_400_BAD_REQUEST)

        tok = TeacherAttendanceQRToken.objects.filter(token=token, is_active=True).first()
        if not tok:
            return Response({'detail': 'Invalid token.'}, status=status.HTTP_400_BAD_REQUEST)
        if tok.expires_at <= timezone.now():
            return Response({'detail': 'Token expired.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            t = request.user.teacher_profile
        except Exception:
            return Response({'detail': 'Teacher profile not linked.'}, status=status.HTTP_400_BAD_REQUEST)

        obj, created = TeacherAttendance.objects.update_or_create(
            teacher=t,
            date=tok.date,
            defaults={
                'status': 'present',
                'method': 'qr',
                'marked_by': request.user,
            }
        )

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TEACHER_ATTENDANCE_QR_SCANNED',
            ip_address=get_client_ip(request),
            details=f'Teacher attendance marked via QR date={tok.date} created={created}.',
        )

        return Response(TeacherAttendanceSerializer(obj).data)

    @action(detail=False, methods=['get'], url_path='mine')
    def mine(self, request):
        """
        Teacher-only: returns attendance history for the currently logged-in teacher.
        Query params:
          - days: int (default 30, max 180)
        """
        if get_role(request.user) != 'teacher':
            return Response({'detail': 'Only teachers can view this.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            t = request.user.teacher_profile
        except Exception:
            return Response({'detail': 'Teacher profile not linked.'}, status=status.HTTP_400_BAD_REQUEST)

        days = int((request.query_params.get('days') or 30) or 30)
        days = max(1, min(days, 180))
        start = timezone.localdate() - timedelta(days=days - 1)

        qs = TeacherAttendance.objects.filter(teacher=t, date__gte=start).order_by('-date')
        return Response(TeacherAttendanceSerializer(qs, many=True).data)


class TimetableViewSet(viewsets.ModelViewSet):
    queryset = Timetable.objects.select_related('school_class').all()
    serializer_class = TimetableSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role == 'reception':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        active_term = _current_term()
        year_q = (self.request.query_params.get('academic_year') or '').strip()
        term_q = (self.request.query_params.get('term_number') or '').strip()
        target_year = int(year_q) if year_q.isdigit() else (active_term.academic_year if active_term else None)
        target_term = int(term_q) if term_q.isdigit() else (active_term.term_number if active_term else None)

        # Optional filters for admins/reception to find a timetable quickly.
        class_id = (self.request.query_params.get('school_class') or '').strip()
        section_q = self.request.query_params.get('section', None)
        section = (section_q or '').strip().upper()
        is_active_q = self.request.query_params.get('is_active')
        detail_action = self.action in ('retrieve', 'update', 'partial_update', 'destroy')
        if detail_action:
            # Allow admins to fetch/deactivate/reactivate rows even when inactive;
            # hard-filtering here orphaned deactivated timetables forever.
            pass
        elif is_active_q is not None:
            qs = qs.filter(is_active=_truthy(is_active_q))
        else:
            qs = qs.filter(is_active=True)
        if target_year and target_term:
            qs = qs.filter(
                Q(academic_year=target_year, term_number=target_term)
                | Q(academic_year__isnull=True, term_number__isnull=True)
            )
        if role == 'superadmin' or is_admin_role(role) or role == 'reception':
            if class_id.isdigit():
                qs = qs.filter(school_class_id=int(class_id))
            # If the client provided the section param, filter even if it's blank.
            if section_q is not None:
                qs = qs.filter(section=section)
            return qs.order_by('school_class__level', 'section', '-academic_year', '-term_number', 'id')

        if role == 'teacher':
            lvl, sec = get_teacher_scope(self.request.user)
            if not lvl or not sec:
                return qs.none()
            return qs.filter(school_class__level=lvl, section=sec).order_by('-academic_year', '-term_number', 'id')

        if role == 'parent':
            # Guardian-link aware: linked parents (not only phone matches) see
            # the timetables of every linked child's class.
            linked = _students_for_parent_user(self.request.user)
            if not linked:
                return qs.none()
            pairs = {(c.current_class_id, (c.section or '').upper()) for c in linked if c.current_class_id}
            if not pairs:
                return qs.none()
            q = Q()
            for (cid, sec) in pairs:
                q |= Q(school_class_id=cid, section=sec)
            return qs.filter(q).order_by('-academic_year', '-term_number', 'id')

        # Student accounts are not linked to Student records yet.
        if role == 'student':
            stu, lvl, sec = get_student_scope(self.request.user)
            if not lvl or sec is None or not stu or not stu.current_class_id:
                return qs.none()
            return qs.filter(school_class_id=stu.current_class_id, section=sec).order_by('-academic_year', '-term_number', 'id')

        return qs.none()

    @action(detail=False, methods=['get'], url_path='mine')
    def mine(self, request):
        chosen: Dict[tuple[int, str], Timetable] = {}
        rows = list(cast(Any, self.get_queryset()))
        for row in rows:
            key = (row.school_class_id, (row.section or '').strip().upper())
            if key not in chosen:
                chosen[key] = row
        data = TimetableSerializer(list(chosen.values()), many=True).data
        return Response(data)

    @action(detail=False, methods=['get'], url_path=r'for-class/(?P<class_id>\d+)/(?P<section>[A-Za-z])')
    def for_class(self, request, class_id, section):
        role = get_role(request.user)
        if role not in (['superadmin', 'reception', 'teacher', 'parent'] + list(ADMIN_ROLES)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        section = (section or '').upper()
        active_term = _current_term()
        tt = None
        if active_term:
            tt = Timetable.objects.filter(
                school_class_id=int(class_id),
                section=section,
                academic_year=active_term.academic_year,
                term_number=active_term.term_number,
                is_active=True,
            ).order_by('id').first()
        if tt is None:
            tt = Timetable.objects.filter(
                school_class_id=int(class_id),
                section=section,
                academic_year__isnull=True,
                term_number__isnull=True,
                is_active=True,
            ).order_by('id').first()
        if not tt:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(TimetableSerializer(tt).data)

    @action(detail=False, methods=['post'], url_path='upsert')
    def upsert(self, request):
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        school_class = request.data.get('school_class')
        section = (request.data.get('section') or '').strip().upper()
        academic_year = request.data.get('academic_year')
        term_number = request.data.get('term_number')
        slots = request.data.get('slots', None)
        cells = request.data.get('cells', None)

        if not school_class or not str(school_class).isdigit():
            return Response({'detail': 'school_class is required.'}, status=status.HTTP_400_BAD_REQUEST)
        # Sections are optional for schools that don't use A/B streams.
        if section and len(section) != 1:
            return Response({'detail': 'section must be a single letter (or leave blank if your school has no sections).'}, status=status.HTTP_400_BAD_REQUEST)
        if slots is None or cells is None:
            return Response({'detail': 'slots and cells are required.'}, status=status.HTTP_400_BAD_REQUEST)
        active_term = _current_term()
        if not str(academic_year or '').isdigit() and active_term:
            academic_year = active_term.academic_year
        if not str(term_number or '').isdigit() and active_term:
            term_number = active_term.term_number
        academic_year = int(academic_year) if str(academic_year or '').isdigit() else None
        term_number = int(term_number) if str(term_number or '').isdigit() else None

        obj, created = Timetable.objects.update_or_create(
            school_class_id=int(school_class),
            section=section,
            academic_year=academic_year,
            term_number=term_number,
            defaults={'slots': slots, 'cells': cells, 'is_active': True},
        )
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TIMETABLE_UPSERTED',
            ip_address=get_client_ip(request),
            details=f'Timetable saved for class_id={school_class} section={section} term={term_number}/{academic_year} (created={created}).',
        )
        return Response(TimetableSerializer(obj).data, status=status.HTTP_200_OK)


class PromotionViewSet(viewsets.ViewSet):
    permission_classes = [permissions.IsAuthenticated, CanManagePromotions]

    def _report_helper(self):
        return ReportCardViewSet()

    @action(detail=False, methods=['get'], url_path=r'students-for-promotion/(?P<class_id>\d+)/(?P<section>[^/.]+)')
    def list_students_for_promotion(self, request, class_id, section):
        try:
            school_class = SchoolClass.objects.get(id=class_id)
        except SchoolClass.DoesNotExist:
            return Response({'detail': 'Class not found.'}, status=status.HTTP_404_NOT_FOUND)

        current_academic_term = _current_term()
        if not current_academic_term:
            return Response({'detail': 'No active academic term found.'}, status=status.HTTP_400_BAD_REQUEST)

        students = Student.objects.filter(current_class=school_class, section=section, status='active')
        helper = self._report_helper()
        assessment_config = _normalize_assessment_config(current_academic_term, getattr(current_academic_term, 'assessment_config', None) or {})
        threshold = float(assessment_config.get('promotion_threshold', 50))

        results = []
        for student in students:
            term_average = helper._term_average_for_student(student, current_academic_term.academic_year, current_academic_term.term_number) or 0
            yearly_average, yearly_term_breakdown = helper._yearly_average_for_student(student, current_academic_term.academic_year)
            decision_basis = yearly_average if current_academic_term.term_number == 3 and yearly_average is not None else term_average

            suggested_decision = 'repeat_year'
            if decision_basis >= threshold:
                if school_class.level == 'P.7':
                    suggested_decision = 'graduate'
                else:
                    suggested_decision = 'promote'
            
            results.append({
                'student_id': student.id,
                'first_name': student.first_name,
                'last_name': student.last_name,
                'student_system_id': student.student_id,
                'term_average': round(term_average, 2),
                'yearly_average': yearly_average,
                'yearly_term_breakdown': yearly_term_breakdown,
                'promotion_basis': 'yearly_average' if current_academic_term.term_number == 3 else 'term_average',
                'suggested_decision': suggested_decision,
                'current_class_level': school_class.level,
                'current_section': section,
                'promotion_notes': student.promotion_notes,
            })

        # Sort students by average score (highest first for position)
        results = sorted(results, key=lambda x: x['term_average'], reverse=True)
        for i, student_data in enumerate(results):
            student_data['class_position'] = i + 1
        
        return Response(results)

    @action(detail=False, methods=['post'], url_path='auto-promote')
    def auto_promote(self, request):
        class_id = request.data.get('class_id')
        section = request.data.get('section')

        try:
            school_class = SchoolClass.objects.get(id=class_id)
        except SchoolClass.DoesNotExist:
            return Response({'detail': 'Class not found.'}, status=status.HTTP_404_NOT_FOUND)

        current_academic_term = _current_term()
        if not current_academic_term:
            return Response({'detail': 'No active academic term found.'}, status=status.HTTP_400_BAD_REQUEST)

        students = Student.objects.filter(current_class=school_class, section=section, status='active')
        helper = self._report_helper()
        assessment_config = _normalize_assessment_config(current_academic_term, getattr(current_academic_term, 'assessment_config', None) or {})
        threshold = float(assessment_config.get('promotion_threshold', 50))

        promotion_suggestions = []
        for student in students:
            term_average = helper._term_average_for_student(student, current_academic_term.academic_year, current_academic_term.term_number) or 0
            yearly_average, yearly_term_breakdown = helper._yearly_average_for_student(student, current_academic_term.academic_year)
            decision_basis = yearly_average if current_academic_term.term_number == 3 and yearly_average is not None else term_average

            decision = 'repeat_year'
            if decision_basis >= threshold:
                if school_class.level == 'P.7':
                    decision = 'graduate'
                else:
                    decision = 'promote'
            
            promotion_suggestions.append({
                'student_id': student.id,
                'decision': decision,
                'term_average': round(term_average, 2),
                'yearly_average': yearly_average,
                'yearly_term_breakdown': yearly_term_breakdown,
                'promotion_basis': 'yearly_average' if current_academic_term.term_number == 3 else 'term_average',
                'notes': student.promotion_notes,
            })
        return Response(promotion_suggestions)

    @action(detail=False, methods=['post'], url_path='confirm')
    def confirm_promotions(self, request):
        promotion_data = request.data.get('promotions', [])
        current_year = date.today().year # Assuming promotions are run at year end

        current_academic_term = _current_term()
        if not current_academic_term or current_academic_term.term_number != 3: # Promotions usually after Term 3
            return Response({'detail': 'Promotions can only be confirmed at the end of Term 3.'}, status=status.HTTP_400_BAD_REQUEST)

        for item in promotion_data:
            student_id = item.get('student_id')
            decision = item.get('decision')
            notes = item.get('notes', '')

            try:
                # Per-student transaction: a failure (PDF, SMS, DB) mid-way must
                # not leave a half-promoted student (previous_class set, class
                # not changed, no audit row).
                with transaction.atomic():
                    student = Student.objects.get(id=student_id)
                    old_class = student.current_class
                    old_section = student.section
                    new_class = None
                    new_section = old_section

                    student.previous_class = old_class
                    student.previous_section = old_section
                    student.promotion_year = current_year
                    student.promotion_term = current_academic_term.term_number
                    student.promotion_notes = notes

                    if decision == 'promote':
                        next_level_map = {'P.1': 'P.2', 'P.2': 'P.3', 'P.3': 'P.4', 'P.4': 'P.5', 'P.5': 'P.6', 'P.6': 'P.7'}
                        next_level = next_level_map.get(old_class.level)
                        if next_level:
                            new_class = SchoolClass.objects.filter(level=next_level).first()
                            if new_class:
                                student.current_class = new_class
                                student.section = new_section
                                student.status = 'active' # Promote to active in new class
                            else:
                                logger.warning(f"Next class level {next_level} not found for student {student.id}")
                                student.status = 'promoted' # Still mark as promoted even if class not found
                        else:
                            student.status = 'promoted' # Can't promote further (e.g. P.7 should graduate)

                    elif decision == 'repeat_year':
                        new_class = old_class
                        student.current_class = new_class
                        student.section = new_section
                        student.status = 'repeating'

                    elif decision == 'graduate':
                        student.status = 'alumnus' # Update status to alumnus
                        student.current_class = None # P.7 graduates are no longer in an active class
                        student.section = None

                        # Create Alumni Register entry
                        alumni_entry = AlumniRegister.objects.create(
                            student=student,
                            graduation_year=current_year
                        )

                        # Generate certificate PDF
                        # Recalculate average and position for P.7 student for certificate
                        marks = Mark.objects.filter(student=student, year=current_academic_term.academic_year, term=current_academic_term.term_number)
                        average_score = marks.aggregate(Avg('score'))['score__avg'] if marks.exists() else 0

                        # This is a simplified class position. In a real scenario, you'd calculate this based on all P.7 students.
                        all_p7_students_marks = Mark.objects.filter(
                            student__current_class__level='P.7',
                            year=current_academic_term.academic_year,
                            term=current_academic_term.term_number
                        ).values('student').annotate(avg_score=Avg('score'))
                        sorted_p7_students = sorted(all_p7_students_marks, key=lambda x: x['avg_score'], reverse=True)
                        class_position = 0
                        for i, s in enumerate(sorted_p7_students):
                            if s['student'] == student.id:
                                class_position = i + 1
                                break

                        pdf_buffer = generate_graduation_certificate_pdf(
                            student=student,
                            academic_year=current_year,
                            average_score=average_score,
                            class_position=class_position
                        )
                        alumni_entry.certificate_pdf.save(f'certificate_{student.student_id}_{current_year}.pdf', ContentFile(pdf_buffer.getvalue()))
                        alumni_entry.save()

                        # Send SMS to parent (best-effort inside the atomic block;
                        # a failure rolls the whole student back for a clean retry)
                        sms_message = f'Congratulations! {student.first_name} has completed P.7 at Bitende Junior School.'
                        if student.parent_phone:
                            send_sms(student.parent_phone, sms_message)

                    elif decision in ['transfer_out', 'withdraw']:
                        # 'withdraw' is not a valid ACADEMIC_STATUS_CHOICES value; map it.
                        student.status = 'withdrawn' if decision == 'withdraw' else 'transfer_out'
                        student.current_class = None
                        student.section = None

                    student.save()

                    PromotionAudit.objects.create(
                        student=student,
                        admin_user=request.user,
                        decision=decision,
                        old_class=old_class,
                        new_class=new_class,
                        notes=notes
                    )
            except Student.DoesNotExist:
                logger.error(f"Student with ID {student_id} not found during promotion confirmation.")
                continue
            except Exception as e:
                logger.error(f"Error processing promotion for student {student_id}: {e}")
                return Response({'detail': f'Error processing some promotions: {e}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        
        return Response({'detail': 'Promotions confirmed and applied successfully.'}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='audit')
    def promotion_audit(self, request):
        audit_records = PromotionAudit.objects.all().order_by('-decision_date')
        serializer = PromotionAuditSerializer(audit_records, many=True)
        return Response(serializer.data)


class AcademicTermViewSet(viewsets.ViewSet):
    # Term info (active term, list, calendar) is display data every signed-in
    # role needs (topbar badge, fee terms, report-card pickers). Mutations stay
    # restricted to term managers.
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        return [CanManageTerms()]

    def list(self, request):
        active_term = _current_term()
        if not active_term:
            return Response([])
        return Response(AcademicTermSerializer(active_term).data)

    @action(detail=False, methods=['get'], url_path='all')
    def all_terms(self, request):
        qs = AcademicTerm.objects.all().order_by('-academic_year', '-term_number', '-start_date')
        return Response(AcademicTermSerializer(qs, many=True).data)

    @action(detail=False, methods=['get'], url_path='active-calendar')
    def active_calendar(self, request):
        term = AcademicTerm.objects.filter(is_archived=False).order_by('-academic_year', '-term_number', '-start_date').first()
        if not term:
            return Response({'detail': 'No active term found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(_serialize_term_calendar(term))

    @action(detail=False, methods=['post'], url_path='start-new')
    def start_new_term(self, request):
        academic_year = request.data.get('academic_year')
        term_number = request.data.get('term_number')
        start_date_str = request.data.get('start_date')
        end_date_str = request.data.get('end_date')
        holiday_break_days = request.data.get('holiday_break_days', 0)
        auto_generate_invoices = request.data.get('auto_generate_invoices', False)
        sms_parents = request.data.get('sms_parents', False)
        open_mark_entry = request.data.get('open_mark_entry', False)
        assessment_config = request.data.get('assessment_config', {})

        if not all([academic_year, term_number, start_date_str, end_date_str]):
            return Response({'detail': 'Missing required term details.'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            academic_year = int(academic_year)
            term_number = int(term_number)
            holiday_break_days = max(0, int(holiday_break_days or 0))
            start_date = date.fromisoformat(start_date_str)
            end_date = date.fromisoformat(end_date_str)
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid term payload. Use numeric year/term and YYYY-MM-DD dates.'}, status=status.HTTP_400_BAD_REQUEST)

        if term_number not in [1, 2, 3]:
            return Response({'detail': 'term_number must be 1, 2, or 3.'}, status=status.HTTP_400_BAD_REQUEST)
        if end_date < start_date:
            return Response({'detail': 'end_date must be after start_date.'}, status=status.HTTP_400_BAD_REQUEST)
        if AcademicTerm.objects.filter(academic_year=academic_year, term_number=term_number).exists():
            return Response({'detail': 'That academic year and term number already exist.'}, status=status.HTTP_400_BAD_REQUEST)
        if _term_overlaps_existing(start_date=start_date, end_date=end_date):
            return Response({'detail': 'The new term overlaps an existing term. Edit the existing term instead.'}, status=status.HTTP_400_BAD_REQUEST)

        # Everything below mutates multiple tables (term archive, new term,
        # attendance archive, bulk invoice generation) and must be all-or-nothing;
        # previously a failure halfway left an archived term with half-generated
        # invoices. SMS stays outside the transaction on purpose (best-effort).
        with transaction.atomic():
            # Archive previous term
            current_active_term = _current_term()
            if current_active_term:
                # Optional policy: auto-hold results for defaulters at term end.
                try:
                    pol = SystemSetting.objects.filter(key='results_policy').values_list('value', flat=True).first()
                    auto_hold = False
                    if isinstance(pol, dict):
                        auto_hold = bool(pol.get('auto_hold_on_term_end', False))
                    if auto_hold:
                        now_ts = timezone.now()
                        reason = (pol.get('default_reason') if isinstance(pol, dict) else None) or 'Outstanding fees'
                        qs = Invoice.objects.filter(
                            academic_year=current_active_term.academic_year,
                            term_number=current_active_term.term_number,
                            status__in=['unpaid', 'partial'],
                        )
                        invoices = list(qs[:5000])
                        n = qs.update(
                            results_blocked=True,
                            results_block_reason=reason,
                            results_blocked_by=request.user,
                            results_blocked_at=now_ts,
                        )
                        ResultsHoldLog.objects.bulk_create([
                            ResultsHoldLog(
                                invoice=inv,
                                action='held',
                                reason=reason,
                                source='term_auto_hold',
                                acted_by=request.user,
                                acted_at=now_ts,
                            )
                            for inv in invoices
                        ])
                        SecurityAuditLog.objects.create(
                            user=request.user,
                            event_type='RESULTS_AUTO_HELD',
                            ip_address=get_client_ip(request),
                            details=f'Auto-held results for {n} defaulters T{current_active_term.term_number}/{current_active_term.academic_year}.',
                        )
                except Exception:
                    pass

                current_active_term.is_archived = True
                current_active_term.save()
                logger.info(f"Archived previous term: {current_active_term}")

            # Create new term
            new_term = AcademicTerm.objects.create(
                academic_year=academic_year,
                term_number=term_number,
                start_date=start_date,
                end_date=end_date,
                assessment_config=_normalize_assessment_config(None, assessment_config),
                holiday_break_days=holiday_break_days,
                auto_generate_invoices_on_start=auto_generate_invoices,
                sms_parents_on_start=sms_parents,
                open_mark_entry_on_start=open_mark_entry,
                is_archived=False # New term is active
            )
            logger.info(f"Created new term: {new_term}")
            _sync_term_calendar_events(new_term)

            # Preserve prior attendance history by archiving it into the completed term.
            if current_active_term:
                Attendance.objects.filter(is_archived=False, academic_year__isnull=True, term_number__isnull=True).update(
                    academic_year=current_active_term.academic_year,
                    term_number=current_active_term.term_number,
                    is_archived=True,
                )
                Attendance.objects.filter(is_archived=False).update(is_archived=True)
                logger.info("Archived active attendance records for the completed term.")

            # Auto-generate invoices
            if auto_generate_invoices:
                active_students = Student.objects.filter(status__in=['active', 'repeating']).select_related('current_class')
                fee_structures = {
                    (fs.school_class_id, fs.term, fs.year): fs
                    for fs in FeeStructure.objects.filter(year=academic_year, term=term_number)
                }
                for student in active_students:
                    fee_structure = fee_structures.get((student.current_class_id, term_number, academic_year))
                    if fee_structure is not None:
                        due = fee_structure.amount
                    else:
                        # Fallback: annual fee / 3 if fee row missing.
                        due = Decimal('0')
                        try:
                            if student.current_class and student.current_class.annual_fee is not None:
                                due = (Decimal(str(student.current_class.annual_fee)) / Decimal('3')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        except Exception:
                            due = Decimal('0')
                        logger.warning(f"No fee structure found; invoice fallback used for student {student.id} in class {student.current_class.level} for term {term_number}")
                    Invoice.objects.update_or_create(
                        student=student,
                        academic_year=new_term.academic_year,
                        term_number=new_term.term_number,
                        defaults={'amount_due': due},
                    )
                logger.info("Completed auto-generation of invoices.")

        # SMS parents
        if sms_parents:
            parent_phones = Student.objects.filter(status__in=['active', 'repeating']).exclude(parent_phone__isnull=True).values_list('parent_phone', flat=True).distinct()
            sms_message = f"Dear Parent, A new term is starting on {new_term.start_date.strftime('%Y-%m-%d')} at Bitende Junior School."
            for phone in parent_phones:
                send_sms(phone, sms_message)
            logger.info("Completed sending SMS to parents.")

        # Open mark-entry (this is more of a UI/front-end flag or a setting)
        if open_mark_entry:
            logger.info("Mark entry is now open for teachers.")
            # You might want to store this in AcademicTerm or a global setting
        
        serializer = AcademicTermSerializer(new_term)
        return Response({'detail': 'New term started successfully.', 'term': serializer.data}, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], url_path='history')
    def term_history(self, request):
        archived_terms = AcademicTerm.objects.filter(is_archived=True).order_by('-academic_year', '-term_number')
        serializer = AcademicTermSerializer(archived_terms, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['patch'], url_path='edit')
    def edit_term(self, request, pk=None):
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data or {}

        if 'start_date' in data:
            try:
                term.start_date = date.fromisoformat(str(data.get('start_date')))
            except Exception:
                return Response({'detail': 'Invalid start_date.'}, status=status.HTTP_400_BAD_REQUEST)
        if 'end_date' in data:
            try:
                term.end_date = date.fromisoformat(str(data.get('end_date')))
            except Exception:
                return Response({'detail': 'Invalid end_date.'}, status=status.HTTP_400_BAD_REQUEST)

        for f in ['holiday_break_days', 'auto_generate_invoices_on_start', 'sms_parents_on_start', 'open_mark_entry_on_start']:
            if f not in data:
                continue
            raw = data.get(f)
            if f == 'holiday_break_days':
                try:
                    setattr(term, f, int(float(raw or 0)))
                except (TypeError, ValueError):
                    return Response({'detail': 'holiday_break_days must be a whole number.'}, status=status.HTTP_400_BAD_REQUEST)
            else:
                # Boolean fields: coerce properly instead of storing raw client strings.
                setattr(term, f, _truthy(raw))
        if 'assessment_config' in data:
            term.assessment_config = _normalize_assessment_config(term, data.get('assessment_config'))

        try:
            term.holiday_break_days = max(0, int(term.holiday_break_days or 0))
        except (TypeError, ValueError):
            return Response({'detail': 'holiday_break_days must be a whole number.'}, status=status.HTTP_400_BAD_REQUEST)

        if term.end_date and term.start_date and term.end_date < term.start_date:
            return Response({'detail': 'end_date must be after start_date.'}, status=status.HTTP_400_BAD_REQUEST)
        if _term_overlaps_existing(start_date=term.start_date, end_date=term.end_date, exclude_term_id=term.id):
            return Response({'detail': 'This term overlaps another saved term.'}, status=status.HTTP_400_BAD_REQUEST)

        term.save()
        _sync_term_calendar_events(term)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TERM_EDITED',
            ip_address=get_client_ip(request),
            details=f'Edited term id={term.id} year={term.academic_year} term={term.term_number}.',
        )
        return Response(AcademicTermSerializer(term).data)

    @action(detail=True, methods=['post'], url_path='configure-assessment')
    def configure_assessment(self, request, pk=None):
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not has_assessment_policy_permission(request.user):
            return Response({'detail': 'Only Super Admin, Director, Head Teacher, and DOS can configure term assessments.'}, status=status.HTTP_403_FORBIDDEN)

        term.assessment_config = _normalize_assessment_config(term, (request.data or {}).get('assessment_config'))
        term.save(update_fields=['assessment_config'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TERM_ASSESSMENT_CONFIGURED',
            ip_address=get_client_ip(request),
            details=f'Configured assessment policy for term id={term.id} year={term.academic_year} term={term.term_number}.',
        )
        return Response(AcademicTermSerializer(term).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='calendar')
    def calendar(self, request, pk=None):
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(_serialize_term_calendar(term))

    @action(detail=True, methods=['post'], url_path='sync-public-holidays')
    def sync_public_holidays(self, request, pk=None):
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)
        _sync_public_holiday_events(term)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TERM_PUBLIC_HOLIDAYS_SYNCED',
            ip_address=get_client_ip(request),
            details=f'Synced public holidays for term id={term.id} year={term.academic_year} term={term.term_number}.',
        )
        return Response(_serialize_term_calendar(term), status=status.HTTP_200_OK)

    @action(detail=True, methods=['delete'], url_path='delete')
    def delete_term(self, request, pk=None): 
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)

        if not term.is_archived:
            return Response({'detail': 'Cannot delete the active term. Archive it first.'}, status=status.HTTP_400_BAD_REQUEST)

        force = _truthy(request.query_params.get('force')) or _truthy((request.data or {}).get('force')) 
        inv_qs = Invoice.objects.filter(academic_year=term.academic_year, term_number=term.term_number) 
        pay_exists = Payment.objects.filter(academic_year=term.academic_year, term_number=term.term_number).exists() 
        if pay_exists: 
            return Response({'detail': 'Cannot delete: payments exist for this term.'}, status=status.HTTP_400_BAD_REQUEST) 
        if inv_qs.exists() and not force: 
            return Response({'detail': 'Cannot delete: invoices exist for this term. Use force=true to delete invoices/marks too.'}, status=status.HTTP_400_BAD_REQUEST) 
        if force and get_role(request.user) != 'superadmin' and not request.user.is_superuser: 
            return Response({'detail': 'Only super admin can force delete a term.'}, status=status.HTTP_403_FORBIDDEN) 
 
        if force: 
            # Destructive cleanup limited to this term/year. 
            Mark.objects.filter(term=term.term_number, year=term.academic_year).delete() 
            inv_qs.delete() 
            InvoiceAdjustment.objects.filter(academic_year=term.academic_year, term_number=term.term_number).delete() 

        tid = term.id
        term.delete()
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TERM_DELETED',
            ip_address=get_client_ip(request),
            details=f'Deleted term id={tid}.',
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=['post'], url_path='lock-marks')
    def lock_marks(self, request, pk=None):
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)

        term.marks_locked = True
        term.marks_locked_at = timezone.now()
        term.marks_locked_by = request.user
        reason = ((request.data or {}).get('reason') or '').strip()
        term.marks_lock_reason = reason or None
        term.save(update_fields=['marks_locked', 'marks_locked_at', 'marks_locked_by', 'marks_lock_reason'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='MARKS_LOCKED',
            ip_address=get_client_ip(request),
            details=f'Locked marks for term id={term.id} T{term.term_number}/{term.academic_year}.',
        )
        return Response(AcademicTermSerializer(term).data)

    @action(detail=True, methods=['post'], url_path='unlock-marks')
    def unlock_marks(self, request, pk=None):
        try:
            term = AcademicTerm.objects.get(pk=pk)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Term not found.'}, status=status.HTTP_404_NOT_FOUND)

        term.marks_locked = False
        term.marks_lock_reason = None
        term.save(update_fields=['marks_locked', 'marks_lock_reason'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='MARKS_UNLOCKED',
            ip_address=get_client_ip(request),
            details=f'Unlocked marks for term id={term.id} T{term.term_number}/{term.academic_year}.',
        )
        return Response(AcademicTermSerializer(term).data)


class ReportCardViewSet(viewsets.ViewSet):
    permission_classes = [permissions.IsAuthenticated, CanManageReportCards]

    def _term_assessment_config(self, academic_year, term_number):
        term = AcademicTerm.objects.filter(academic_year=academic_year, term_number=term_number).first()
        config = _normalize_assessment_config(term, getattr(term, 'assessment_config', None) or {})
        exam_types = list(ExamType.objects.filter(id__in=config['selected_exam_type_ids']))
        exam_type_map = {exam.id: exam for exam in exam_types}
        config['selected_exam_types'] = [
            {
                'id': exam.id,
                'name': exam.name,
                'exam_type': exam.exam_type,
                'weight': config['weights'].get(str(exam.id)),
            }
            for exam in sorted(exam_types, key=lambda item: config['selected_exam_type_ids'].index(item.id))
        ]
        config['exam_type_map'] = exam_type_map
        return config

    def _grade_for_score(self, score: float, grading_scale_data: list[dict]):
        """
        Returns (grade, points) for a 0-100 score.
        grading_scale_data items may contain: min_score, max_score, grade, points (optional).
        """
        try:
            s = float(score or 0)
        except Exception:
            s = 0.0
        grade = "N/A"
        points = None
        for gs in (grading_scale_data or []):
            try:
                mn = float(gs.get('min_score'))
                mx = float(gs.get('max_score'))
            except Exception:
                continue
            if mn <= s <= mx:
                grade = str(gs.get('grade') or 'N/A')
                pts = gs.get('points', None)
                try:
                    points = int(pts) if pts is not None and str(pts).strip() != '' else None
                except Exception:
                    points = None
                break
        return grade, points

    def _remark_for_score(self, score: float, grading_scale_data: list[dict], *, mode='grade_band'):
        selected_grade = None
        selected_remark = None
        try:
            s = float(score or 0)
        except Exception:
            s = 0.0
        for gs in (grading_scale_data or []):
            try:
                mn = float(gs.get('min_score'))
                mx = float(gs.get('max_score'))
            except Exception:
                continue
            if mn <= s <= mx:
                selected_grade = str(gs.get('grade') or 'N/A')
                selected_remark = str(gs.get('remark') or gs.get('remarks') or gs.get('implication') or '').strip() or None
                break
        if selected_remark and mode == 'grade_band':
            return selected_remark
        if s >= 85:
            return 'Excellent performance'
        if s >= 70:
            return 'Very good performance'
        if s >= 60:
            return 'Good progress'
        if s >= 50:
            return 'Fair performance'
        if s >= 40:
            return 'Needs more support'
        return 'Below expectation'

    def _grading_scale_for_student(self, student):
        grading_scale = GradingScale.objects.filter(school_class=student.current_class, is_default=False).first()
        if not grading_scale:
            grading_scale = GradingScale.objects.filter(is_default=True).first()
        return grading_scale.scale_data if grading_scale else []

    def _group_student_term_marks(self, student, term_number, academic_year):
        marks = list(
            Mark.objects.filter(student=student, term=term_number, year=academic_year)
            .select_related('exam_type')
            .order_by('subject', 'exam_type__name', 'id')
        )
        assessment_config = self._term_assessment_config(academic_year, term_number)
        selected_ids = [int(x) for x in assessment_config.get('selected_exam_type_ids', [])]
        selected_set = set(selected_ids)
        weight_map = assessment_config.get('weights', {})
        grouped = {}
        for mark in marks:
            subject_key = str(getattr(mark, 'subject', '') or '').strip()
            if not subject_key:
                continue
            bucket = grouped.setdefault(subject_key, {
                'subject': subject_key,
                'scores': [],
                'exam_types': [],
                'remarks': [],
                'weighted_total': 0.0,
                'weight_used': 0.0,
            })
            score = float(getattr(mark, 'score', 0) or 0)
            bucket['scores'].append(score)
            exam_name = getattr(getattr(mark, 'exam_type', None), 'name', None) or 'Term entry'
            bucket['exam_types'].append(exam_name)
            exam_id = getattr(mark, 'exam_type_id', None)
            if exam_id and exam_id in selected_set:
                try:
                    weight = float(weight_map.get(str(int(exam_id)), 0))
                except Exception:
                    weight = 0.0
                bucket['weighted_total'] += (score * weight)
                bucket['weight_used'] += weight
            remark = str(getattr(mark, 'remarks', '') or '').strip()
            if remark:
                bucket['remarks'].append(remark)

        rows = []
        for _, bucket in sorted(grouped.items(), key=lambda item: item[0].lower()):
            if bucket['weight_used'] > 0:
                avg_score = round(bucket['weighted_total'] / bucket['weight_used'], 2)
            else:
                avg_score = round(sum(bucket['scores']) / len(bucket['scores']), 2) if bucket['scores'] else 0.0
            rows.append({
                'subject': bucket['subject'],
                'score': avg_score,
                'exam_count': len(bucket['scores']),
                'exam_types': bucket['exam_types'],
                'remarks': ' | '.join(bucket['remarks'][:3]),
            })
        return marks, rows, assessment_config

    def _subject_analytics(self, subject_rows, grading_scale_data, *, remark_mode='grade_band'):
        enriched = []
        total_points = 0
        points_known = False
        for row in subject_rows:
            grade, pts = self._grade_for_score(row['score'], grading_scale_data)
            if pts is not None:
                points_known = True
                total_points += int(pts)
            enriched.append({
                'subject': row['subject'],
                'score': float(row['score']),
                'max_score': 100,
                'percentage': float(row['score']),
                'grade': grade,
                'points': pts,
                'remarks': row.get('remarks') or self._remark_for_score(float(row['score']), grading_scale_data, mode=remark_mode),
                'exam_count': int(row.get('exam_count') or 0),
                'exam_types': row.get('exam_types') or [],
            })
        return enriched, (int(total_points) if points_known else None)

    def _term_average_for_student(self, student, academic_year, term_number):
        _, rows, _ = self._group_student_term_marks(student, term_number, academic_year)
        if not rows:
            return None
        return round(sum(row['score'] for row in rows) / len(rows), 2)

    def _yearly_average_for_student(self, student, academic_year):
        averages = []
        term_breakdown = []
        for term_number in [1, 2, 3]:
            avg = self._term_average_for_student(student, academic_year, term_number)
            term_breakdown.append({'term_number': term_number, 'average': avg})
            if avg is not None:
                averages.append(avg)
        yearly_average = round(sum(averages) / len(averages), 2) if averages else None
        return yearly_average, term_breakdown

    def _attendance_impact_label(self, attendance_percentage):
        pct = float(attendance_percentage or 0)
        if pct >= 90:
            return 'Strong attendance support'
        if pct >= 75:
            return 'Attendance is acceptable'
        if pct >= 60:
            return 'Attendance may be affecting performance'
        return 'Low attendance is a risk factor'

    def _class_position_for_student(self, student, term_number, academic_year):
        peers = Student.objects.filter(current_class=student.current_class, section=student.section, status='active')
        ranked = []
        for peer in peers:
            _, rows, _ = self._group_student_term_marks(peer, term_number, academic_year)
            if not rows:
                continue
            avg = sum(r['score'] for r in rows) / len(rows)
            ranked.append({'student_id': peer.id, 'avg_score': avg})
        ranked.sort(key=lambda item: item['avg_score'], reverse=True)
        for idx, row in enumerate(ranked, start=1):
            if row['student_id'] == student.id:
                return idx
        return 0

    def _attendance_percentage(self, student, academic_term):
        return _term_attendance_percentage(student, academic_term)

    def _strengths_and_weaknesses(self, enriched_rows):
        ordered = sorted(enriched_rows, key=lambda row: row['score'], reverse=True)
        strengths = [
            {'subject': row['subject'], 'score': row['score'], 'grade': row['grade']}
            for row in ordered[:3]
        ]
        weaknesses = [
            {'subject': row['subject'], 'score': row['score'], 'grade': row['grade']}
            for row in sorted(enriched_rows, key=lambda row: row['score'])[:3]
        ]
        return strengths, weaknesses

    def _class_level_analytics(self, school_class, term_number, academic_year, *, section=None):
        students = Student.objects.filter(current_class=school_class, status='active')
        if section:
            students = students.filter(section=section)
        try:
            academic_term = AcademicTerm.objects.get(term_number=term_number, academic_year=academic_year)
        except AcademicTerm.DoesNotExist:
            academic_term = None

        assessment_config = self._term_assessment_config(academic_year, term_number)
        threshold = float(assessment_config.get('promotion_threshold', 50) or 50)
        previous_term = int(term_number) - 1 if int(term_number) > 1 else None
        subject_buckets = {}
        student_rows = []
        for student in students:
            _, subject_rows, _ = self._group_student_term_marks(student, term_number, academic_year)
            if not subject_rows:
                continue
            term_average = round(sum(row['score'] for row in subject_rows) / len(subject_rows), 2)
            previous_average = self._term_average_for_student(student, academic_year, previous_term) if previous_term else None
            trend_delta = round(term_average - float(previous_average or 0), 2) if previous_average is not None else None
            attendance_percentage = self._attendance_percentage(student, academic_term) if academic_term else 0
            student_rows.append({
                'student_id': student.id,
                'student_name': f"{student.first_name} {student.last_name}".strip(),
                'student_system_id': student.student_id,
                'section': student.section,
                'term_average': term_average,
                'previous_term_average': previous_average,
                'trend_delta': trend_delta,
                'attendance_percentage': round(float(attendance_percentage or 0), 2),
                'attendance_impact': self._attendance_impact_label(attendance_percentage),
            })
            for row in subject_rows:
                bucket = subject_buckets.setdefault(row['subject'], [])
                bucket.append(float(row['score'] or 0))

        class_average = round(sum(row['term_average'] for row in student_rows) / len(student_rows), 2) if student_rows else 0
        ranked_students = sorted(student_rows, key=lambda row: row['term_average'], reverse=True)
        for idx, row in enumerate(ranked_students, start=1):
            row['class_position'] = idx

        top_improvers = [
            row for row in sorted(
                [item for item in ranked_students if item['trend_delta'] is not None],
                key=lambda item: item['trend_delta'],
                reverse=True,
            )[:5]
        ]
        at_risk_students = []
        for row in sorted(ranked_students, key=lambda item: item['term_average']):
            risk_reasons = []
            if row['term_average'] < threshold:
                risk_reasons.append('Below promotion threshold')
            if row['attendance_percentage'] < 75:
                risk_reasons.append('Attendance concern')
            if risk_reasons:
                at_risk_students.append({**row, 'risk_reasons': risk_reasons})
        subject_heatmap = []
        for subject, scores in sorted(subject_buckets.items(), key=lambda item: item[0].lower()):
            if not scores:
                continue
            avg_score = round(sum(scores) / len(scores), 2)
            pass_rate = round((sum(1 for score in scores if score >= threshold) / len(scores)) * 100, 2)
            subject_heatmap.append({
                'subject': subject,
                'average_score': avg_score,
                'highest_score': round(max(scores), 2),
                'lowest_score': round(min(scores), 2),
                'pass_rate': pass_rate,
                'performance_band': self._attendance_impact_label(avg_score),
            })

        strongest_subject = max(subject_heatmap, key=lambda item: item['average_score']) if subject_heatmap else None
        weakest_subject = min(subject_heatmap, key=lambda item: item['average_score']) if subject_heatmap else None
        return {
            'class_id': school_class.id,
            'class_level': school_class.level,
            'section': section,
            'term_number': int(term_number),
            'academic_year': int(academic_year),
            'students_with_results': len(ranked_students),
            'class_average': class_average,
            'promotion_threshold': threshold,
            'top_improvers': top_improvers,
            'at_risk_students': at_risk_students[:8],
            'subject_heatmap': subject_heatmap,
            'strongest_subject': strongest_subject,
            'weakest_subject': weakest_subject,
        }

    @action(detail=False, methods=['get'], url_path=r'generate/(?P<student_id>\d+)/(?P<term_number>\d+)/(?P<academic_year>\d+)')
    def generate_single_report_card(self, request, student_id, term_number, academic_year):
        try:
            student = Student.objects.get(id=student_id)
            academic_term = AcademicTerm.objects.get(term_number=term_number, academic_year=academic_year)
        except (Student.DoesNotExist, AcademicTerm.DoesNotExist):
            return Response({'detail': 'Student or Academic Term not found.'}, status=status.HTTP_404_NOT_FOUND)
        
        # Permissions check: Parents/Students can only view their own report cards
        # Note: Student accounts are not linked to Student records in this codebase yet.
        try:
            role = request.user.profile.role
            parent_phone = request.user.profile.phone_number
        except UserProfile.DoesNotExist:
            role = 'superadmin' if request.user.is_superuser else None
            parent_phone = None

        if role == 'parent':
            linked = StudentGuardianLink.objects.filter(parent_user=request.user, student=student, is_active=True).exists()
            phone_ok = bool(parent_phone and parent_phone in [student.parent_phone, student.parent_phone2])
            if not (linked or phone_ok):
                return Response({'detail': "Permission denied to view this student's report card."}, status=status.HTTP_403_FORBIDDEN)
        if role == 'student':
            # Convention: student portal username == Student.student_id
            if (request.user.username or '').strip() != student.student_id:
                return Response({'detail': "Permission denied to view another student's report card."}, status=status.HTTP_403_FORBIDDEN)

        # Results hold due to fees (only enforced for parent/student views).
        if role in ['parent', 'student']:
            inv = Invoice.objects.filter(student=student, academic_year=academic_year, term_number=term_number).first()
            if inv and getattr(inv, 'results_blocked', False):
                msg = inv.results_block_reason or 'Results are temporarily unavailable. Please clear outstanding fees.'
                return Response({'detail': msg}, status=status.HTTP_403_FORBIDDEN)
            

        raw_marks, subject_rows, assessment_config = self._group_student_term_marks(student, term_number, academic_year)
        if not raw_marks:
            return Response({'detail': 'No marks found for this student in the specified term.'}, status=status.HTTP_404_NOT_FOUND)

        overall_average = (sum(row['score'] for row in subject_rows) / len(subject_rows)) if subject_rows else 0
        class_position = self._class_position_for_student(student, term_number, academic_year)
        attendance_percentage = self._attendance_percentage(student, academic_term)
        grading_scale_data = self._grading_scale_for_student(student)
        marks_rows, aggregate_points = self._subject_analytics(subject_rows, grading_scale_data, remark_mode=assessment_config.get('remark_mode', 'grade_band'))
        overall_grade, _ = self._grade_for_score(float(overall_average or 0), grading_scale_data)

        pdf_buffer = generate_report_card_pdf(
            student=student,
            academic_term=academic_term,
            marks_rows=marks_rows,
            overall_average=float(overall_average or 0),
            overall_grade=overall_grade,
            aggregate_points=aggregate_points,
            class_position=class_position,
            attendance_percentage=float(attendance_percentage or 0),
            grading_scale_data=grading_scale_data,
        )

        response = HttpResponse(pdf_buffer.getvalue(), content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="report_card_{student.student_id}_Term{term_number}_{academic_year}.pdf"'
        SecurityAuditLog.objects.create(user=request.user, event_type='REPORT_CARD_GENERATED', ip_address=get_client_ip(request), details=f'Report card generated for {student.first_name} {student.last_name} by {request.user.username}.')
        return response

    @action(detail=False, methods=['get'], url_path=r'summary/(?P<student_id>\d+)/(?P<term_number>\d+)/(?P<academic_year>\d+)')
    def summary(self, request, student_id, term_number, academic_year):
        """
        Partial-release endpoint: returns summary metrics even when PDF is held due to fees.
        Parent/student can access their own summary; staff can access any.
        """
        try:
            student = Student.objects.get(id=student_id)
            academic_term = AcademicTerm.objects.get(term_number=term_number, academic_year=academic_year)
        except (Student.DoesNotExist, AcademicTerm.DoesNotExist):
            return Response({'detail': 'Student or Academic Term not found.'}, status=status.HTTP_404_NOT_FOUND)

        role = get_role(request.user)
        if role == 'parent':
            parent_phone = getattr(getattr(request.user, 'profile', None), 'phone_number', None)
            linked = StudentGuardianLink.objects.filter(parent_user=request.user, student=student, is_active=True).exists()
            phone_ok = bool(parent_phone and parent_phone in [student.parent_phone, student.parent_phone2])
            if not (linked or phone_ok):
                return Response({'detail': "Permission denied."}, status=status.HTTP_403_FORBIDDEN)
        if role == 'student':
            if (request.user.username or '').strip() != student.student_id:
                return Response({'detail': "Permission denied."}, status=status.HTTP_403_FORBIDDEN)

        raw_marks, subject_rows, assessment_config = self._group_student_term_marks(student, term_number, academic_year)
        if not raw_marks:
            return Response({'detail': 'No marks found for this student in the specified term.'}, status=status.HTTP_404_NOT_FOUND)

        grading_scale_data = self._grading_scale_for_student(student)
        marks_rows, aggregate_points = self._subject_analytics(subject_rows, grading_scale_data, remark_mode=assessment_config.get('remark_mode', 'grade_band'))
        overall_average = (sum(row['score'] for row in subject_rows) / len(subject_rows)) if subject_rows else 0
        overall_grade, _ = self._grade_for_score(float(overall_average or 0), grading_scale_data)
        class_position = self._class_position_for_student(student, term_number, academic_year)
        attendance_percentage = self._attendance_percentage(student, academic_term)
        strengths, weaknesses = self._strengths_and_weaknesses(marks_rows)
        yearly_average, yearly_term_breakdown = self._yearly_average_for_student(student, int(academic_year))
        previous_term = int(term_number) - 1 if int(term_number) > 1 else None
        previous_term_average = self._term_average_for_student(student, int(academic_year), previous_term) if previous_term else None
        trend_delta = round(float(overall_average or 0) - float(previous_term_average or 0), 2) if previous_term_average is not None else None

        inv = Invoice.objects.filter(student=student, academic_year=academic_year, term_number=term_number).first()
        held = bool(inv and getattr(inv, 'results_blocked', False)) if role in ['parent', 'student'] else False
        return Response({
            'student_id': student.id,
            'student_system_id': student.student_id,
            'student_name': f"{student.first_name} {student.last_name}".strip(),
            'academic_year': int(academic_year),
            'term_number': int(term_number),
            'overall_average': float(overall_average or 0),
            'overall_grade': overall_grade,
            'aggregate_points': aggregate_points,
            'class_position': class_position,
            'attendance_percentage': float(attendance_percentage or 0),
            'subjects_count': len(subject_rows),
            'exam_entries_count': len(raw_marks),
            'strengths': strengths,
            'weaknesses': weaknesses,
            'subject_breakdown': marks_rows,
            'automatic_remark': self._remark_for_score(float(overall_average or 0), grading_scale_data, mode=assessment_config.get('remark_mode', 'grade_band')),
            'trend_from_previous_term': {
                'previous_term_number': previous_term,
                'previous_term_average': previous_term_average,
                'delta': trend_delta,
            },
            'attendance_impact': self._attendance_impact_label(attendance_percentage),
            'yearly_average': yearly_average,
            'yearly_term_breakdown': yearly_term_breakdown,
            'assessment_config': {
                'selected_exam_types': assessment_config.get('selected_exam_types', []),
                'promotion_threshold': assessment_config.get('promotion_threshold', 50),
                'remark_mode': assessment_config.get('remark_mode', 'grade_band'),
            },
            'results_blocked': held,
            'results_block_reason': (inv.results_block_reason if inv else None),
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path=r'class-analytics/(?P<class_id>\d+)/(?P<term_number>\d+)/(?P<academic_year>\d+)')
    def class_analytics(self, request, class_id, term_number, academic_year):
        role = get_role(request.user)
        # SECURITY: whole-class performance data must not leak to parents/students.
        if not (request.user.is_superuser or role == 'superadmin' or is_admin_role(role) or role in ['reception', 'teacher']):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            school_class = SchoolClass.objects.get(id=class_id)
            AcademicTerm.objects.get(term_number=term_number, academic_year=academic_year)
        except SchoolClass.DoesNotExist:
            return Response({'detail': 'Class not found.'}, status=status.HTTP_404_NOT_FOUND)
        except AcademicTerm.DoesNotExist:
            return Response({'detail': 'Academic term not found.'}, status=status.HTTP_404_NOT_FOUND)

        section = str(request.query_params.get('section') or '').strip().upper() or None
        data = self._class_level_analytics(school_class, int(term_number), int(academic_year), section=section)
        return Response(data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='email-all-parents')
    def email_all_parents(self, request):
        role = get_role(request.user)
        # SECURITY: mass-emailing class report cards is a staff operation.
        if not (request.user.is_superuser or role == 'superadmin' or is_admin_role(role) or role == 'reception'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        class_id = request.data.get('class_id')
        term_number = request.data.get('term_number')
        academic_year = request.data.get('academic_year')

        if not all([class_id, term_number, academic_year]):
            return Response({'detail': 'Missing class, term, or academic year.'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            school_class = SchoolClass.objects.get(id=class_id)
            academic_term = AcademicTerm.objects.get(term_number=term_number, academic_year=academic_year)
        except (SchoolClass.DoesNotExist, AcademicTerm.DoesNotExist):
            return Response({'detail': 'Class or Academic Term not found.'}, status=status.HTTP_404_NOT_FOUND)

        students_in_class = Student.objects.filter(current_class=school_class, status='active')
        emails_sent_count = 0
        not_emailed_students = []

        for student in students_in_class:
            parent_emails = _guardian_emails_for_student(student)
            if parent_emails:
                raw_marks, subject_rows, assessment_config = self._group_student_term_marks(student, term_number, academic_year)
                if raw_marks:
                    overall_average = (sum(row['score'] for row in subject_rows) / len(subject_rows)) if subject_rows else 0
                    class_position = self._class_position_for_student(student, term_number, academic_year)
                    attendance_percentage = self._attendance_percentage(student, academic_term)
                    grading_scale_data = self._grading_scale_for_student(student)
                    marks_rows, aggregate_points = self._subject_analytics(subject_rows, grading_scale_data, remark_mode=assessment_config.get('remark_mode', 'grade_band'))
                    overall_grade, _ = self._grade_for_score(float(overall_average or 0), grading_scale_data)
 
                    pdf_buffer = generate_report_card_pdf( 
                        student=student, 
                        academic_term=academic_term, 
                        marks_rows=marks_rows, 
                        overall_average=float(overall_average or 0), 
                        overall_grade=overall_grade, 
                        aggregate_points=aggregate_points, 
                        class_position=class_position, 
                        attendance_percentage=float(attendance_percentage or 0), 
                        grading_scale_data=grading_scale_data 
                    ) 
                    
                    email_subject = f'Bitende Junior School - {student.first_name} {student.last_name} Report Card, Term {academic_term.term_number} {academic_year}'
                    email_body = render_to_string('school/emails/report_card_email.html', {
                        'student_name': f'{student.first_name} {student.last_name}',
                        'class_level': school_class.level,
                        'overall_average': overall_average,
                        'class_position': class_position,
                        'next_term_start_date': academic_term.end_date + timedelta(days=academic_term.holiday_break_days) # Simplified next term start date
                    })

                    from django.core.mail import EmailMessage
                    email_message = EmailMessage(email_subject, email_body, settings.DEFAULT_FROM_EMAIL, parent_emails)
                    email_message.attach(f'report_card_{student.student_id}_Term{term_number}_{academic_year}.pdf', pdf_buffer.getvalue(), 'application/pdf')
                    email_message.send()

                    emails_sent_count += 1
                    SecurityAuditLog.objects.create(user=request.user, event_type='REPORT_CARD_EMAILED', ip_address=get_client_ip(request), details=f'Report card emailed to {", ".join(parent_emails)} for student {student.first_name} {student.last_name}.')
                else:
                    not_emailed_students.append(f'{student.first_name} {student.last_name} (No marks)')
            else:
                not_emailed_students.append(f'{student.first_name} {student.last_name} (No parent email)')
        
        return Response({
            'detail': f'Successfully sent {emails_sent_count} report cards.',
            'not_emailed': not_emailed_students
        }, status=status.HTTP_200_OK)


class GradingScaleViewSet(viewsets.ModelViewSet):
    queryset = GradingScale.objects.all()
    serializer_class = GradingScaleSerializer
    permission_classes = [permissions.IsAuthenticated, CanManageGrading]

    def perform_create(self, serializer):
        with transaction.atomic():
            if serializer.validated_data.get('is_default'):
                GradingScale.objects.update(is_default=False)
            serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        with transaction.atomic():
            if serializer.validated_data.get('is_default'):
                GradingScale.objects.exclude(id=serializer.instance.id).update(is_default=False)
            serializer.save()

    @action(detail=False, methods=['post'], url_path='set-default')
    def set_default_grading_scale(self, request):
        grading_scale_id = request.data.get('id')
        if not grading_scale_id:
            return Response({'detail': 'Grading scale ID is required.'}, status=status.HTTP_400_BAD_REQUEST)
        
        try:
            with transaction.atomic():
                # Set all others to not default
                GradingScale.objects.update(is_default=False)
                # Set the selected one as default
                grading_scale = GradingScale.objects.get(id=grading_scale_id)
                grading_scale.is_default = True
                grading_scale.save()
                SecurityAuditLog.objects.create(user=request.user, event_type='DEFAULT_GRADING_SCALE_SET', ip_address=get_client_ip(request), details=f'Default grading scale set to {grading_scale.name} by {request.user.username}.')
            return Response({'detail': f'Grading scale {grading_scale.name} set as default.'}, status=status.HTTP_200_OK)
        except GradingScale.DoesNotExist:
            return Response({'detail': 'Grading scale not found.'}, status=status.HTTP_404_NOT_FOUND)
        except Exception as e:
            SecurityAuditLog.objects.create(user=request.user, event_type='DEFAULT_GRADING_SCALE_SET_FAILED', ip_address=get_client_ip(request), details=f'Failed to set default grading scale: {e}')
            return Response({'detail': f'Error setting default grading scale: {e}'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class DocumentDraftViewSet(viewsets.ModelViewSet):
    queryset = DocumentDraft.objects.select_related('created_by', 'school_class', 'subject', 'printed_by').all().order_by('-created_at')
    serializer_class = DocumentDraftSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        user = self.request.user
        if role == 'teacher':
            qs = qs.filter(
                Q(created_by=user) |
                Q(workflow_status='published', library_scope__in=['all', 'teacher'])
            )
        elif role == 'bursar':
            qs = qs.filter(
                Q(created_by=user) |
                Q(workflow_status='published', library_scope__in=['all', 'bursar'])
            )
        elif role == 'reception':
            qs = qs.filter(
                Q(created_by=user) |
                Q(workflow_status='published', library_scope__in=['all', 'reception']) |
                Q(workflow_status='published', library_scope='admin')
            )
        elif role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(self.request, self):
            pass
        else:
            return qs.none()

        library_scope = (self.request.query_params.get('library_scope') or '').strip().lower()
        if library_scope:
            qs = qs.filter(library_scope=library_scope)
        workflow_status = (self.request.query_params.get('workflow_status') or '').strip().lower()
        if workflow_status:
            qs = qs.filter(workflow_status=workflow_status)
        template_key = (self.request.query_params.get('template_key') or '').strip()
        if template_key:
            qs = qs.filter(template_key=template_key)

        latest_only = str(self.request.query_params.get('latest') or '').strip().lower() in ('1', 'true', 'yes')
        if latest_only:
            ordered = qs.order_by('template_key', '-version_number', '-id')
            seen = set()
            keep_ids = []
            for doc in ordered:
                key = doc.template_key or f"id:{doc.id}"
                if key in seen:
                    continue
                seen.add(key)
                keep_ids.append(doc.id)
            qs = qs.filter(id__in=keep_ids)
        return qs

    def perform_create(self, serializer):
        role = get_role(self.request.user)
        if role not in ['teacher', 'reception', 'bursar'] and not (IsSuperUser().has_permission(self.request, self) or is_admin_role(role)):
            raise PermissionDenied('Only teachers/admin/reception can create drafts.')
        library_scope = serializer.validated_data.get('library_scope') or 'all'
        if not _role_matches_library_scope(role, library_scope) and not (IsSuperUser().has_permission(self.request, self) or is_admin_role(role)):
            raise PermissionDenied('Your role cannot create templates in this library scope.')
        serializer.save(
            created_by=self.request.user,
            template_key=uuid.uuid4().hex,
            version_number=1,
            workflow_status='draft',
        )

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(request, self)):
            return Response({'detail': 'Only administrators can approve templates.'}, status=status.HTTP_403_FORBIDDEN)
        if doc.workflow_status not in ['draft', 'approved']:
            return Response({'detail': 'Only draft templates can be approved.'}, status=status.HTTP_400_BAD_REQUEST)
        doc.workflow_status = 'approved'
        doc.workflow_notes = (request.data or {}).get('workflow_notes') or doc.workflow_notes
        doc.approved_at = timezone.now()
        doc.approved_by = request.user
        doc.save(update_fields=['workflow_status', 'workflow_notes', 'approved_at', 'approved_by', 'updated_at'])
        return Response(DocumentDraftSerializer(doc).data)

    @action(detail=True, methods=['post'], url_path='publish')
    def publish(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(request, self)):
            return Response({'detail': 'Only administrators can publish templates.'}, status=status.HTTP_403_FORBIDDEN)
        force = _truthy((request.data or {}).get('force'))
        if doc.workflow_status != 'approved' and not force:
            return Response({'detail': 'Template must be approved before publishing.'}, status=status.HTTP_400_BAD_REQUEST)
        doc.workflow_status = 'published'
        if not doc.approved_at:
            doc.approved_at = timezone.now()
            doc.approved_by = request.user
        doc.published_at = timezone.now()
        doc.published_by = request.user
        doc.save(update_fields=['workflow_status', 'approved_at', 'approved_by', 'published_at', 'published_by', 'updated_at'])
        return Response(DocumentDraftSerializer(doc).data)

    @action(detail=True, methods=['post'], url_path='new-version')
    def new_version(self, request, pk=None):
        base = self.get_object()
        role = get_role(request.user)
        if role not in ['teacher', 'reception', 'bursar'] and not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(request, self)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        same_key = base.template_key or uuid.uuid4().hex
        last_ver = DocumentDraft.objects.filter(template_key=same_key).aggregate(maxv=Max('version_number')).get('maxv') or 1
        new_doc = DocumentDraft.objects.create(
            created_by=request.user,
            kind=base.kind,
            title=base.title,
            body=base.body,
            school_class=base.school_class,
            subject=base.subject,
            status='draft',
            template_key=same_key,
            version_number=int(last_ver) + 1,
            previous_version=base,
            workflow_status='draft',
            library_scope=base.library_scope,
            header_preset=base.header_preset,
            footer_preset=base.footer_preset,
            include_signature_block=base.include_signature_block,
            include_school_stamp=base.include_school_stamp,
        )
        return Response(DocumentDraftSerializer(new_doc).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='submit')
    def submit(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if role != 'teacher' and not (IsSuperUser().has_permission(request, self) or is_admin_role(role)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if doc.status not in ['draft', 'rejected']:
            return Response({'detail': 'Only drafts can be submitted.'}, status=status.HTTP_400_BAD_REQUEST)
        doc.status = 'submitted'
        doc.submitted_at = timezone.now()
        doc.save(update_fields=['status', 'submitted_at', 'updated_at'])
        try:
            notify_roles(['reception'], category='system', title='New print draft submitted', message=doc.title, link_page='printdesk', link_object_id=doc.id)
        except Exception:
            pass
        return Response(DocumentDraftSerializer(doc).data)

    @action(detail=True, methods=['post'], url_path='mark-printed')
    def mark_printed(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if role != 'reception' and not IsSuperUser().has_permission(request, self):
            return Response({'detail': 'Only reception/superadmin can mark printed.'}, status=status.HTTP_403_FORBIDDEN)
        doc.status = 'printed'
        doc.printed_at = timezone.now()
        doc.printed_by = request.user
        doc.save(update_fields=['status', 'printed_at', 'printed_by', 'updated_at'])
        try:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='PRINT_DOC_MARKED',
                ip_address=get_client_ip(request),
                details=f'DocumentDraft {doc.id} marked printed.',
            )
        except Exception:
            pass
        return Response(DocumentDraftSerializer(doc).data)

    @action(detail=True, methods=['post'], url_path='preview-merge')
    def preview_merge(self, request, pk=None):
        doc = self.get_object()
        try:
            targets, audience = _resolve_document_merge_targets(doc, request)
        except ValidationError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        if not targets:
            return Response({'detail': 'Choose a student or class before previewing.'}, status=status.HTTP_400_BAD_REQUEST)
        preview = _render_document_merge(doc, targets[0], request, audience=audience)
        return Response({
            'count': len(targets),
            'audience': audience,
            'preview': preview,
        })

    @action(detail=True, methods=['post'], url_path='queue-merge')
    def queue_merge(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if role not in ['teacher', 'reception'] and not (IsSuperUser().has_permission(request, self) or is_admin_role(role)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            targets, audience = _resolve_document_merge_targets(doc, request)
        except ValidationError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        if not targets:
            return Response({'detail': 'Choose a student or class before queuing letters.'}, status=status.HTTP_400_BAD_REQUEST)

        documents = [_render_document_merge(doc, student, request, audience=audience) for student in targets]
        class_id = request.data.get('school_class') or doc.school_class_id
        school_class = SchoolClass.objects.filter(id=class_id).first() if str(class_id or '').isdigit() else doc.school_class
        item = PrintQueueItem.objects.create(
            kind='mail_merge_letter',
            status='queued',
            title=f"{doc.title} ({len(documents)} letter{'s' if len(documents) != 1 else ''})"[:200],
            note=f"Audience: {audience}",
            student=targets[0] if len(targets) == 1 else None,
            payload={
                'documents': documents,
                'document_draft_id': doc.id,
                'audience': audience,
                'school_class_id': school_class.id if school_class else None,
            },
            is_sensitive=False,
            expires_at=timezone.now() + timedelta(days=7),
            requested_by=request.user,
        )
        if role != 'reception':
            try:
                notify_roles(
                    ['reception'],
                    category='system',
                    title='Mail merge letters queued',
                    message=f'{doc.title} ({len(documents)} recipient(s))',
                    link_page='printqueue',
                    link_object_id=item.id,
                    school_class=school_class,
                )
            except Exception:
                pass
        return Response({'detail': 'Letters queued for printing.', 'print_queue_id': item.id, 'count': len(documents)})

    @action(detail=True, methods=['post'], url_path='send-merge')
    def send_merge(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if role not in ['teacher', 'reception'] and not (IsSuperUser().has_permission(request, self) or is_admin_role(role)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        channel = str((request.data or {}).get('channel') or 'email').strip().lower()
        if channel not in {'email', 'sms'}:
            return Response({'detail': 'channel must be email or sms.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            targets, audience = _resolve_document_merge_targets(doc, request)
        except ValidationError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        if not targets:
            return Response({'detail': 'Choose a student or class before sending.'}, status=status.HTTP_400_BAD_REQUEST)

        sent = 0
        skipped = 0
        failures = []
        for student in targets:
            rendered = _render_document_merge(doc, student, request, audience=audience)
            recipient = rendered['recipient_email'] if channel == 'email' else rendered['recipient_phone']
            if not recipient:
                skipped += 1
                continue
            try:
                if channel == 'email':
                    ok = send_email(
                        subject=rendered['title'],
                        recipient_list=[recipient],
                        template_name='school/emails/communication_email.html',
                        context={
                            'title': rendered['title'],
                            'recipient_name': rendered['recipient_name'],
                            'student_name': rendered['student_name'],
                            'student_id': rendered['student_id'],
                            'class_label': rendered['class_label'],
                            'body': rendered['body_text'],
                            'body_html': rendered['body_html'],
                        },
                    )
                else:
                    ok = bool(send_sms(recipient, f"{rendered['title']} | {rendered['body_text']}"))
                if ok:
                    sent += 1
                else:
                    failures.append(student.student_id)
            except Exception:
                failures.append(student.student_id)

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='MAIL_MERGE_SENT',
            ip_address=get_client_ip(request),
            details=f'DocumentDraft {doc.id} sent via {channel}: sent={sent}, skipped={skipped}, failed={len(failures)}.',
        )
        return Response({
            'detail': f'{channel.upper()} delivery completed.',
            'sent': sent,
            'skipped': skipped,
            'failed': failures,
            'audience': audience,
        })

    @action(detail=True, methods=['post'], url_path='schedule-campaign')
    def schedule_campaign(self, request, pk=None):
        doc = self.get_object()
        role = get_role(request.user)
        if role not in ['teacher', 'reception', 'bursar'] and not (role == 'superadmin' or is_admin_role(role) or IsSuperUser().has_permission(request, self)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        channel = str((request.data or {}).get('channel') or 'email').strip().lower()
        if channel not in {'email', 'sms'}:
            return Response({'detail': 'channel must be email or sms.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            scheduled_for = _parse_schedule_datetime((request.data or {}).get('scheduled_for'))
            targets, audience = _resolve_document_merge_targets(doc, request)
        except ValidationError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        if not targets:
            return Response({'detail': 'Choose a student or class before scheduling.'}, status=status.HTTP_400_BAD_REQUEST)

        retry_limit = int((request.data or {}).get('retry_limit') or 2)
        retry_delay_minutes = int((request.data or {}).get('retry_delay_minutes') or 30)
        class_id = (request.data or {}).get('school_class') or doc.school_class_id
        student_id = (request.data or {}).get('student')

        campaign = CommunicationCampaign.objects.create(
            document=doc,
            channel=channel,
            audience=audience,
            school_class_id=int(class_id) if str(class_id or '').isdigit() else None,
            student_id=int(student_id) if str(student_id or '').isdigit() else None,
            scheduled_for=scheduled_for,
            retry_limit=max(0, min(retry_limit, 10)),
            retry_delay_minutes=max(1, min(retry_delay_minutes, 1440)),
            notes=(request.data or {}).get('notes') or '',
            created_by=request.user,
            status='scheduled',
        )
        seeded = _seed_campaign_deliveries(campaign, doc, targets, request, audience=audience)
        _refresh_campaign_summary(campaign)
        if campaign.scheduled_for <= timezone.now():
            _run_campaign(campaign, request, actor=request.user)
        return Response({
            'detail': 'Campaign scheduled.',
            'campaign': CommunicationCampaignSerializer(campaign).data,
            'seeded': seeded,
        }, status=status.HTTP_201_CREATED)


class ExamPaperViewSet(viewsets.ModelViewSet):
    queryset = ExamPaper.objects.select_related('school_class', 'subject', 'teacher', 'printed_by').all().order_by('-created_at')
    serializer_class = ExamPaperSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        if role == 'teacher':
            try:
                t = self.request.user.teacher_profile
                return qs.filter(teacher=t)
            except Exception:
                return qs.none()
        if role == 'reception' or IsSuperUser().has_permission(self.request, self) or is_admin_role(role):
            return qs
        return qs.none()

    def create(self, request, *args, **kwargs):
        role = get_role(request.user)
        if role != 'teacher' and not (IsSuperUser().has_permission(request, self) or is_admin_role(role)):
            return Response({'detail': 'Only teachers/admin can upload exams.'}, status=status.HTTP_403_FORBIDDEN)

        data = request.data or {}
        title = (data.get('title') or '').strip()
        file_url = (data.get('file_url') or '').strip()
        description = (data.get('description') or '').strip() or None
        school_class = data.get('school_class') if str(data.get('school_class') or '').isdigit() else None
        section = (data.get('section') or '').strip().upper()
        subject = data.get('subject') if str(data.get('subject') or '').isdigit() else None

        if not title or not file_url:
            return Response({'detail': 'title and file_url are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if section and len(section) != 1:
            return Response({'detail': 'section must be a single letter (or blank).'}, status=status.HTTP_400_BAD_REQUEST)

        teacher = None
        if role == 'teacher':
            try:
                teacher = request.user.teacher_profile
            except Exception:
                return Response({'detail': 'Teacher profile not linked.'}, status=status.HTTP_400_BAD_REQUEST)

        obj = ExamPaper.objects.create(
            title=title,
            description=description,
            school_class_id=int(school_class) if school_class else None,
            section=section or '',
            subject_id=int(subject) if subject else None,
            teacher=teacher,
            file_url=file_url,
            status='draft',
        )
        try:
            SecurityAuditLog.objects.create(user=request.user, event_type='EXAM_UPLOADED', ip_address=get_client_ip(request), details=f'ExamPaper {obj.id} uploaded.')
        except Exception:
            pass
        return Response(ExamPaperSerializer(obj).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='submit')
    def submit(self, request, pk=None):
        obj = self.get_object()
        role = get_role(request.user)
        if role != 'teacher' and not (IsSuperUser().has_permission(request, self) or is_admin_role(role)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if obj.status != 'draft':
            return Response({'detail': 'Only draft exams can be submitted.'}, status=status.HTTP_400_BAD_REQUEST)
        obj.status = 'submitted'
        obj.submitted_at = timezone.now()
        obj.save(update_fields=['status', 'submitted_at', 'updated_at'])
        try:
            notify_roles(['reception'], category='academic', title='New exam uploaded for printing', message=obj.title, link_page='printdesk', link_object_id=obj.id)
        except Exception:
            pass
        return Response(ExamPaperSerializer(obj).data)

    @action(detail=True, methods=['post'], url_path='mark-printed')
    def mark_printed(self, request, pk=None):
        obj = self.get_object()
        role = get_role(request.user)
        if role != 'reception' and not IsSuperUser().has_permission(request, self):
            return Response({'detail': 'Only reception/superadmin can mark printed.'}, status=status.HTTP_403_FORBIDDEN)
        obj.status = 'printed'
        obj.printed_at = timezone.now()
        obj.printed_by = request.user
        obj.save(update_fields=['status', 'printed_at', 'printed_by', 'updated_at'])
        try:
            SecurityAuditLog.objects.create(
                user=request.user,
                event_type='PRINT_EXAM_MARKED',
                ip_address=get_client_ip(request),
                details=f'ExamPaper {obj.id} marked printed.',
            )
        except Exception:
            pass
        return Response(ExamPaperSerializer(obj).data)


class ExamTypeViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = ExamType.objects.all()
    serializer_class = ExamTypeSerializer
    # Teachers must be able to LIST exam types (assessment pickers, exam-stage
    # flows); creating/editing them stays with term managers.
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        return [CanManageTerms()]

    simple_filters = ['is_active', 'exam_type']
    search_fields = ['name', 'description']
    ordering_fields = ['name', 'created_at']
    ordering = ['name']


class AcademicCalendarEventViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = AcademicCalendarEvent.objects.all()
    serializer_class = AcademicCalendarEventSerializer
    # Calendar events (holidays, exam dates) are read-only info for every role.
    permission_classes = [permissions.IsAuthenticated]

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        return [CanManageTerms()]

    simple_filters = ['academic_term', 'event_type', 'exam_type']
    search_fields = ['title', 'description']
    ordering_fields = ['event_date', 'created_at']
    ordering = ['event_date']

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

