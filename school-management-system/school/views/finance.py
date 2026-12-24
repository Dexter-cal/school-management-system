"""Bitende SMS viewsets: finance (split from the former monolithic views.py)."""
from .common import *  # noqa: F401,F403  (helpers, constants, permission classes)
from .common import (  # explicit imports for names used below
    ADMIN_ROLE_LIST,
    IsFinanceUser,
    IsPayrollUser,
    IsSuperUser,
    SimpleFilterMixin,
    _adjustments_for_term,
    _base_due_for_term,
    _build_cashbook_handover,
    _build_cashbook_snapshot,
    _class_extras_for_term,
    _current_term,
    _ensure_cashbook_handover_notification,
    _get_parent_contacts,
    _handover_alert_context,
    _handover_alert_is_due,
    _mobile_provider_failure,
    _mobile_provider_success,
    _next_receipt_number,
    _normalize_msisdn,
    _opening_balance_before_term,
    _parse_positive_amount,
    _payment_method_label,
    _payments_for_term,
    _record_fee_reminder_log,
    _refresh_finance_commitments,
    _require_active_term_target,
    _students_for_parent_user,
    _term_attendance_percentage,
    _term_covers_range,
    _to_decimal,
    _truthy,
    get_client_ip,
    get_role,
    get_student_scope,
    is_admin_role,
    notify_roles,
    notify_user,
)
from .academics import ReportCardViewSet  # print-queue report cards reuse the canonical computation

__all__ = ['CashbookCloseViewSet', 'ClassChargeViewSet', 'DepositBatchViewSet', 'ExpenseCategoryViewSet', 'ExpenseViewSet', 'FeePromiseViewSet', 'FeeReminderLogViewSet', 'FeeStructureViewSet', 'InstallmentPlanViewSet', 'InvoiceAdjustmentViewSet', 'InvoiceViewSet', 'PaymentSubmissionViewSet', 'PaymentViewSet', 'PrintQueueViewSet', 'StaffPayrollViewSet', 'StudentDebtRecordViewSet', 'TeacherAllowanceViewSet', 'TeacherSalaryViewSet', 'TermInstallmentPlanViewSet']


class FeeStructureViewSet(viewsets.ModelViewSet):
    queryset = FeeStructure.objects.all()
    serializer_class = FeeStructureSerializer

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [permissions.IsAuthenticated()]
        role = get_role(self.request.user)
        if role == 'superadmin' or is_admin_role(role) or role == 'bursar':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    @action(detail=False, methods=['post'], url_path='copy-previous')
    def copy_previous(self, request):
        """
        Bulk-copy fee structures from one term to another (amounts that
        already exist for the target term are left untouched).
        Payload: {from_year, from_term, to_year, to_term}
        """
        role = get_role(request.user)
        if not (role == 'superadmin' or is_admin_role(role) or role == 'bursar'):
            return Response({'detail': 'Only admins and the bursar can copy fee structures.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            from_year = int(request.data.get('from_year'))
            from_term = int(request.data.get('from_term'))
            to_year = int(request.data.get('to_year'))
            to_term = int(request.data.get('to_term'))
        except (TypeError, ValueError):
            return Response({'detail': 'from_year, from_term, to_year, and to_term are required numbers.'}, status=status.HTTP_400_BAD_REQUEST)
        if not (1 <= from_term <= 3 and 1 <= to_term <= 3):
            return Response({'detail': 'Term numbers must be 1, 2, or 3.'}, status=status.HTTP_400_BAD_REQUEST)
        if (from_year, from_term) == (to_year, to_term):
            return Response({'detail': 'Source and target term are the same.'}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            sources = list(FeeStructure.objects.select_related('school_class').filter(year=from_year, term=from_term))
            created = 0
            skipped = 0
            for src in sources:
                exists = FeeStructure.objects.filter(
                    school_class=src.school_class, year=to_year, term=to_term
                ).exists()
                if exists:
                    skipped += 1
                    continue
                FeeStructure.objects.create(
                    school_class=src.school_class,
                    year=to_year,
                    term=to_term,
                    amount=src.amount,
                )
                created += 1
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='FEES_COPIED',
            ip_address=get_client_ip(request),
            details=f'Copied {created} fee structure(s) from T{from_term}/{from_year} to T{to_term}/{to_year} (skipped {skipped}).',
        )
        return Response({'copied': created, 'skipped': skipped, 'source_count': len(sources)})


class ClassChargeViewSet(viewsets.ModelViewSet):
    queryset = ClassCharge.objects.select_related('school_class', 'created_by').all().order_by('-academic_year', '-term_number', 'school_class__level', 'title')
    serializer_class = ClassChargeSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _is_staff_role(self, role):
        return role in ['superadmin', 'bursar', 'reception'] or is_admin_role(role)

    def get_permissions(self):
        role = get_role(self.request.user)
        if self.action == 'mine':
            return [permissions.IsAuthenticated()]
        if self.request.method in permissions.SAFE_METHODS:
            if self._is_staff_role(role):
                return [permissions.IsAuthenticated()]
            return [permissions.IsAdminUser()]
        if role in ['superadmin', 'bursar'] or is_admin_role(role):
            return [permissions.IsAuthenticated()]
        return [permissions.IsAdminUser()]

    def perform_create(self, serializer):
        data = serializer.validated_data
        active_term = _current_term()
        year = data.get('academic_year')
        term_number = data.get('term_number')
        if year is None and active_term:
            year = active_term.academic_year
        if term_number is None and active_term:
            term_number = active_term.term_number
        if year is not None and term_number is not None:
            term_obj = _require_active_term_target(year, term_number, label='term_number')
            due_date = data.get('due_date')
            if due_date is not None and not _term_covers_range(term_obj, due_date):
                raise DRFValidationError({'due_date': f'due_date must fall within Term {term_obj.term_number} {term_obj.academic_year}.'})
        obj = serializer.save(created_by=self.request.user, academic_year=year, term_number=term_number)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='CLASS_CHARGE_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Class charge created: {obj.school_class.level}{(obj.section or "")} - {obj.title}',
        )

    def perform_update(self, serializer):
        data = serializer.validated_data
        year = data.get('academic_year', serializer.instance.academic_year)
        term_number = data.get('term_number', serializer.instance.term_number)
        if year is not None and term_number is not None:
            term_obj = _require_active_term_target(year, term_number, label='term_number')
            due_date = data.get('due_date', serializer.instance.due_date)
            if due_date is not None and not _term_covers_range(term_obj, due_date):
                raise DRFValidationError({'due_date': f'due_date must fall within Term {term_obj.term_number} {term_obj.academic_year}.'})
        obj = serializer.save(academic_year=year, term_number=term_number)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='CLASS_CHARGE_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Class charge updated: {obj.school_class.level}{(obj.section or "")} - {obj.title}',
        )

    def perform_destroy(self, instance):
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='CLASS_CHARGE_DELETED',
            ip_address=get_client_ip(self.request),
            details=f'Class charge deleted: {instance.school_class.level}{(instance.section or "")} - {instance.title}',
        )
        return super().perform_destroy(instance)

    def get_queryset(self):
        qs = super().get_queryset()
        role = get_role(self.request.user)
        if not self._is_staff_role(role):
            # Do not allow non-staff to browse charges via list/retrieve. They must use /mine/.
            return qs.none()

        class_id = (self.request.query_params.get('class_id') or '').strip()
        year = (self.request.query_params.get('year') or '').strip()
        term = (self.request.query_params.get('term') or '').strip()
        active = (self.request.query_params.get('active') or '').strip()
        published = (self.request.query_params.get('published') or '').strip()

        if class_id.isdigit():
            qs = qs.filter(school_class_id=int(class_id))
        if year.isdigit():
            qs = qs.filter(academic_year=int(year))
        if term.isdigit():
            qs = qs.filter(term_number=int(term))
        if active:
            qs = qs.filter(is_active=_truthy(active))
        if published:
            qs = qs.filter(is_published=_truthy(published))
        return qs

    @action(detail=False, methods=['get'], url_path='mine')
    def mine(self, request):
        """
        Parent/student view of charges for their own class(es) only.
        Returns grouped results per student for convenience in the SPA.
        """
        role = get_role(request.user)
        if role not in ['parent', 'student']:
            return Response({'detail': 'Only parent/student users can access this.'}, status=status.HTTP_403_FORBIDDEN)

        active_term = _current_term()
        year = active_term.academic_year if active_term else None
        term = active_term.term_number if active_term else None

        def charges_for_student(stu):
            if not stu or not stu.current_class_id:
                return []
            sec = (stu.section or '').strip().upper()
            q = ClassCharge.objects.filter(
                school_class_id=stu.current_class_id,
                is_active=True,
                is_published=True,
            ).filter(Q(section__isnull=True) | Q(section='') | Q(section=sec))
            if year is not None and term is not None:
                q = q.filter(
                    Q(academic_year__isnull=True) | Q(academic_year=year)
                ).filter(
                    Q(term_number__isnull=True) | Q(term_number=term)
                )
            return ClassChargeSerializer(q.order_by('due_date', 'title'), many=True).data

        if role == 'student':
            stu, _, _ = get_student_scope(request.user)
            if not stu:
                return Response({'students': []})
            return Response({
                'term': AcademicTermSerializer(active_term).data if active_term else None,
                'students': [{
                    'student': StudentSerializer(stu).data,
                    'charges': charges_for_student(stu),
                }]
            })

        # parent
        linked = _students_for_parent_user(request.user)
        if not linked:
            return Response({'students': []})
        kids = Student.objects.select_related('current_class').filter(id__in=[s.id for s in linked]).order_by('current_class__level', 'section', 'student_id')
        out = []
        for s in kids:
            out.append({
                'student': StudentSerializer(s).data,
                'charges': charges_for_student(s),
            })
        return Response({'term': AcademicTermSerializer(active_term).data if active_term else None, 'students': out})


class PrintQueueViewSet(viewsets.ModelViewSet):
    """
    Unified print queue for Reception: admission letters, credentials, report cards.
    """

    queryset = PrintQueueItem.objects.all().order_by('-created_at')
    serializer_class = PrintQueueItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    def _can_view(self, role: str) -> bool:
        return role in ['superadmin', 'reception'] or is_admin_role(role)

    def get_queryset(self):
        role = get_role(self.request.user)
        if not self._can_view(role):
            return PrintQueueItem.objects.none()
        qs = super().get_queryset()

        status_v = (self.request.query_params.get('status') or '').strip().lower()
        kind = (self.request.query_params.get('kind') or '').strip().lower()
        if status_v:
            qs = qs.filter(status=status_v)
        if kind:
            qs = qs.filter(kind=kind)
        return qs

    def create(self, request, *args, **kwargs):
        role = get_role(request.user)
        if not self._can_view(role):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        kind = (request.data or {}).get('kind')
        title = (request.data or {}).get('title') or ''
        note = (request.data or {}).get('note') or None
        student_id = (request.data or {}).get('student_id')
        teacher_id = (request.data or {}).get('teacher_id')
        payload = (request.data or {}).get('payload') or {}

        if kind not in dict(getattr(PrintQueueItem, '_meta').get_field('kind').choices):
            return Response({'detail': 'Invalid kind.'}, status=status.HTTP_400_BAD_REQUEST)

        student = Student.objects.filter(id=student_id).first() if str(student_id).isdigit() else None
        teacher = Teacher.objects.filter(id=teacher_id).first() if str(teacher_id).isdigit() else None

        safe_title = (title or '').strip()
        if not safe_title:
            if kind == 'report_card' and student:
                safe_title = f"Report card: {student.first_name} {student.last_name}".strip()
            elif student:
                safe_title = f"{kind.replace('_',' ').title()}: {student.first_name} {student.last_name}".strip()
            elif teacher:
                safe_title = f"{kind.replace('_',' ').title()}: {teacher.first_name} {teacher.last_name}".strip()
            else:
                safe_title = kind.replace('_', ' ').title()

        is_sensitive = bool((request.data or {}).get('is_sensitive', False))
        expires_hours = int((request.data or {}).get('expires_hours') or (24 if is_sensitive else 168))
        expires_at = timezone.now() + timedelta(hours=max(1, min(expires_hours, 24 * 14)))

        obj = PrintQueueItem.objects.create(
            kind=kind,
            status='queued',
            title=safe_title,
            note=(str(note).strip() if note else None),
            student=student,
            teacher=teacher,
            payload=payload if isinstance(payload, dict) else {},
            is_sensitive=is_sensitive,
            expires_at=expires_at,
            requested_by=request.user,
        )
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PRINTQ_ENQUEUED',
            ip_address=get_client_ip(request),
            details=f'Enqueued print item id={obj.id} kind={kind} sensitive={is_sensitive}.',
        )
        return Response(self.get_serializer(obj).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=['post'], url_path='cancel')
    def cancel(self, request, pk=None):
        role = get_role(request.user)
        if not self._can_view(role):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        obj = self.get_object()
        if obj.status in ['printed', 'cancelled', 'expired']:
            return Response({'detail': f'Already {obj.status}.'}, status=status.HTTP_400_BAD_REQUEST)
        obj.status = 'cancelled'
        obj.save(update_fields=['status', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PRINTQ_CANCELLED',
            ip_address=get_client_ip(request),
            details=f'Cancelled print item id={obj.id}.',
        )
        return Response(self.get_serializer(obj).data)

    @action(detail=True, methods=['get'], url_path='pdf')
    def pdf(self, request, pk=None):
        role = get_role(request.user)
        if not self._can_view(role):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        obj = self.get_object()

        if obj.status == 'expired' or obj.is_expired():
            obj.status = 'expired'
            if obj.is_sensitive and not obj.wiped_at:
                obj.payload = {}
                obj.wiped_at = timezone.now()
            obj.save(update_fields=['status', 'payload', 'wiped_at', 'updated_at'])
            return Response({'detail': 'This print item has expired.'}, status=status.HTTP_410_GONE)

        payload = obj.payload or {}
        login_url = payload.get('login_url') or request.build_absolute_uri('/')

        if obj.kind == 'mail_merge_letter':
            documents = payload.get('documents') or []
            pdf_buffer = generate_mail_merge_letter_pdf(documents, bundle_title=obj.title or 'Letters')
            fn = f"mail_merge_{obj.id}.pdf"
            return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

        if obj.kind == 'staff_credentials':
            pdf_buffer = generate_staff_credential_pdf(
                payload.get('staff_name') or obj.title,
                payload.get('role') or 'staff',
                payload.get('username') or '',
                payload.get('password') or '',
                login_url,
            )
            fn = f"staff_credentials_{(payload.get('username') or 'staff')}.pdf"
            return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

        if obj.kind == 'teacher_credentials':
            if not obj.teacher:
                return Response({'detail': 'Teacher missing for this item.'}, status=status.HTTP_400_BAD_REQUEST)
            pdf_buffer = generate_teacher_credential_pdf(
                obj.teacher,
                payload.get('username'),
                payload.get('password'),
                login_url,
            )
            fn = f"teacher_credentials_{obj.teacher.employee_id or obj.teacher.id}.pdf"
            return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

        if obj.kind in ['admission_letter', 'student_credentials', 'parent_credentials', 'report_card']:
            if not obj.student:
                return Response({'detail': 'Student missing for this item.'}, status=status.HTTP_400_BAD_REQUEST)

            if obj.kind == 'report_card':
                term_number = payload.get('term_number')
                academic_year = payload.get('academic_year')
                if not (str(term_number).isdigit() and str(academic_year).isdigit()):
                    return Response({'detail': 'term_number and academic_year are required for report cards.'}, status=status.HTTP_400_BAD_REQUEST)
                term_number = int(term_number)
                academic_year = int(academic_year)
                academic_term = AcademicTerm.objects.filter(term_number=term_number, academic_year=academic_year).first()
                if not academic_term:
                    return Response({'detail': 'Academic term not found.'}, status=status.HTTP_404_NOT_FOUND)

                marks = Mark.objects.filter(student=obj.student, term=term_number, year=academic_year)
                if not marks.exists():
                    return Response({'detail': 'No marks found for this student in the specified term.'}, status=status.HTTP_404_NOT_FOUND)

                # Use the SAME computation as ReportCardViewSet.generate_single_report_card
                # so a printed report card can never disagree with the on-screen one
                # (the old inline copy ignored exam-type weighting and aggregated
                # raw mark rows instead of weighted subject averages).
                helper = ReportCardViewSet()
                raw_marks, subject_rows, assessment_config = helper._group_student_term_marks(obj.student, term_number, academic_year)
                grading_scale_data = helper._grading_scale_for_student(obj.student)
                marks_rows, aggregate_points = helper._subject_analytics(
                    subject_rows, grading_scale_data, remark_mode=assessment_config.get('remark_mode', 'grade_band')
                )
                overall_average = round(sum(r['score'] for r in subject_rows) / len(subject_rows), 2) if subject_rows else 0.0
                overall_grade, _ = helper._grade_for_score(float(overall_average or 0), grading_scale_data)
                class_position = helper._class_position_for_student(obj.student, term_number, academic_year)
                attendance_percentage = _term_attendance_percentage(obj.student, academic_term)

                pdf_buffer = generate_report_card_pdf(
                    student=obj.student,
                    academic_term=academic_term,
                    marks_rows=marks_rows,
                    overall_average=float(overall_average or 0),
                    overall_grade=overall_grade,
                    aggregate_points=aggregate_points,
                    class_position=class_position,
                    attendance_percentage=float(attendance_percentage or 0),
                    grading_scale_data=grading_scale_data,
                )
                fn = f"report_card_{obj.student.student_id}_Term{term_number}_{academic_year}.pdf"
                return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

            if obj.kind == 'admission_letter':
                tmpl = None
                try:
                    v = SystemSetting.objects.filter(key='admission_letter_template').values_list('value', flat=True).first()
                    if isinstance(v, dict):
                        tmpl = v.get('text') or None
                    elif isinstance(v, str):
                        tmpl = v or None
                except Exception:
                    tmpl = None
                pdf_buffer = generate_admission_letter_pdf(
                    obj.student,
                    login_url,
                    parent_username=payload.get('parent_username'),
                    parent_password=payload.get('parent_password'),
                    student_username=payload.get('student_username'),
                    student_password=payload.get('student_password'),
                    template_text=tmpl,
                )
                fn = f"admission_letter_{obj.student.student_id}.pdf"
                return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

            # Credentials
            if obj.kind == 'parent_credentials':
                pdf_buffer = generate_parent_credential_pdf(
                    parent_name=obj.student.parent_name or 'Parent/Guardian',
                    student_name=f"{obj.student.first_name} {obj.student.last_name}",
                    student_id=obj.student.student_id,
                    login_url=login_url,
                    phone_number=payload.get('parent_username') or obj.student.parent_phone,
                    password=payload.get('parent_password'),
                )
                fn = f"parent_credentials_{obj.student.student_id}.pdf"
                return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

            # default to student credentials
            pdf_buffer = generate_student_credential_pdf(
                student_name=f"{obj.student.first_name} {obj.student.last_name}",
                student_username=payload.get('student_username') or obj.student.student_id,
                student_password=payload.get('student_password'),
                login_url=login_url,
            )
            fn = f"student_credentials_{obj.student.student_id}.pdf"
            return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

        return Response({'detail': 'Unsupported print kind.'}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=['post'], url_path='mark-printed')
    def mark_printed(self, request, pk=None):
        role = get_role(request.user)
        if role not in ['superadmin', 'reception'] and not is_admin_role(role):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        obj = self.get_object()
        if obj.status == 'printed':
            return Response({'detail': 'Already printed.'}, status=status.HTTP_400_BAD_REQUEST)
        obj.status = 'printed'
        obj.printed_by = request.user
        obj.printed_at = timezone.now()
        if obj.is_sensitive:
            obj.payload = {}
            obj.wiped_at = timezone.now()
        obj.save(update_fields=['status', 'printed_by', 'printed_at', 'payload', 'wiped_at', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PRINTQ_PRINTED',
            ip_address=get_client_ip(request),
            details=f'Marked print item id={obj.id} printed (sensitive={obj.is_sensitive}).',
        )
        return Response(self.get_serializer(obj).data)


class PaymentViewSet(viewsets.ModelViewSet):
    queryset = Payment.objects.select_related('student', 'student__current_class', 'received_by', 'approved_by', 'submitted_by', 'deposit_batch').all().order_by('-received_at')
    serializer_class = PaymentSerializer
    permission_classes = [IsFinanceUser]
    PROOF_PAYMENT_METHODS = {'bank'}

    def _can_manage_sensitive_payments(self, user) -> bool:
        role = get_role(user)
        return bool(user and user.is_authenticated and (user.is_superuser or role in ('superadmin', 'bursar')))

    def _can_approve_bank_slips(self, user) -> bool:
        # Approvals are restricted to Bursar or Super Admin.
        return self._can_manage_sensitive_payments(user)

    def _is_submitted_payment_proof(self, payment) -> bool:
        return bool(
            payment
            and (payment.submitted_by_id or payment.receipt_image_url)
            and (payment.method or '').lower() in self.PROOF_PAYMENT_METHODS
        )

    def _payment_proof_label(self, method) -> str:
        return f"{_payment_method_label(method)} proof"

    def get_queryset(self):
        qs = super().get_queryset()
        q = (self.request.query_params.get('q') or '').strip()
        student_pk = (self.request.query_params.get('student') or '').strip()
        status_v = (self.request.query_params.get('status') or '').strip()
        method_v = (self.request.query_params.get('method') or '').strip()
        class_id = (self.request.query_params.get('class_id') or '').strip()
        date_from = (self.request.query_params.get('date_from') or '').strip()
        date_to = (self.request.query_params.get('date_to') or '').strip()
        year_v = (self.request.query_params.get('academic_year') or '').strip()
        term_v = (self.request.query_params.get('term_number') or '').strip()
        batch_id = (self.request.query_params.get('deposit_batch') or '').strip()
        unbatched = (self.request.query_params.get('unbatched') or '').strip().lower()

        if student_pk.isdigit():
            qs = qs.filter(student_id=int(student_pk))
        if status_v:
            qs = qs.filter(status=status_v)
        if method_v:
            qs = qs.filter(method=method_v)
        if class_id.isdigit():
            qs = qs.filter(student__current_class_id=int(class_id))
        if year_v.isdigit():
            qs = qs.filter(academic_year=int(year_v))
        if term_v.isdigit():
            qs = qs.filter(term_number=int(term_v))
        if batch_id.isdigit():
            qs = qs.filter(deposit_batch_id=int(batch_id))
        if unbatched in ('1', 'true', 'yes'):
            qs = qs.filter(deposit_batch__isnull=True)
        if date_from:
            try:
                qs = qs.filter(received_at__date__gte=date.fromisoformat(date_from))
            except Exception:
                pass
        if date_to:
            try:
                qs = qs.filter(received_at__date__lte=date.fromisoformat(date_to))
            except Exception:
                pass
        if q:
            qs = qs.filter(
                Q(student__student_id__icontains=q)
                | Q(student__first_name__icontains=q)
                | Q(student__last_name__icontains=q)
                | Q(student__parent_name__icontains=q)
                | Q(student__parent_phone__icontains=q)
                | Q(reference__icontains=q)
                | Q(receipt_number__icontains=q)
            )
        return qs

    @action(detail=False, methods=['post'], url_path='bulk-review')
    def bulk_review(self, request):
        """
        Finance: bulk approve/reject submitted bank-payment proofs.
        Payload:
          { "ids": [1,2,3], "action": "approve"|"reject", "reason": "...", "review_notes": "..." }
        """
        data = request.data or {}
        ids = data.get('ids') or []
        action_v = (data.get('action') or '').strip().lower()
        reason = (data.get('reason') or '').strip()
        review_notes = (data.get('review_notes') or '').strip()

        if not (isinstance(ids, list) and ids):
            return Response({'detail': 'ids[] is required.'}, status=status.HTTP_400_BAD_REQUEST)
        if action_v not in ('approve', 'reject'):
            return Response({'detail': 'action must be approve or reject.'}, status=status.HTTP_400_BAD_REQUEST)

        if not self._can_approve_bank_slips(request.user):
            return Response({'detail': 'Only Bursar or Super Admin can approve/reject submitted bank-payment proofs.'}, status=status.HTTP_403_FORBIDDEN)

        # Coerce ids to ints
        clean_ids = []
        for x in ids:
            try:
                clean_ids.append(int(x))
            except Exception:
                pass
        clean_ids = list(dict.fromkeys(clean_ids))[:400]
        if not clean_ids:
            return Response({'detail': 'No valid ids provided.'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        d = timezone.localdate()
        updated = []
        skipped = 0

        with transaction.atomic():
            for pid in clean_ids:
                p = Payment.objects.select_related('student').filter(id=pid).first()
                if not p:
                    skipped += 1
                    continue

                # Only submitted proof payments are handled here.
                if not self._is_submitted_payment_proof(p):
                    skipped += 1
                    continue

                if action_v == 'approve':
                    if p.status not in ['pending', 'rejected']:
                        skipped += 1
                        continue
                    p.status = 'approved'
                    p.approved_by = request.user
                    p.approved_at = now
                    if review_notes:
                        p.review_notes = review_notes
                    if not p.receipt_number:
                        p.receipt_number = _next_receipt_number(p)
                    p.save(update_fields=['status', 'approved_by', 'approved_at', 'review_notes', 'receipt_number', 'updated_at'])
                    self._recompute_invoice(p.student_id, p.academic_year, p.term_number)
                    _refresh_finance_commitments(p.student, p.academic_year, p.term_number)
                    updated.append(p)
                    continue

                # reject
                if p.status not in ['pending']:
                    skipped += 1
                    continue
                p.status = 'rejected'
                if reason:
                    p.notes = (p.notes or '') + (('\n' if p.notes else '') + f"Rejected: {reason}")
                if review_notes:
                    p.review_notes = review_notes
                p.save(update_fields=['status', 'notes', 'review_notes', 'updated_at'])
                updated.append(p)

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYMENT_BULK_REVIEW',
            ip_address=get_client_ip(request),
            details=f'Bulk {action_v} payments count={len(updated)} skipped={skipped}.',
        )
        return Response({
            'action': action_v,
            'updated': len(updated),
            'skipped': skipped,
            'ids': [p.id for p in updated][:200],
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='export-csv')
    def export_csv(self, request):
        """
        Export filtered payments list as CSV (same filters as list endpoint).
        """
        import csv
        from django.utils.text import slugify

        qs = self.get_queryset().order_by('-received_at')[:5000]
        resp = HttpResponse(content_type='text/csv; charset=utf-8')
        d = timezone.localdate()
        fn = f"payments_{d.isoformat()}.csv"
        resp['Content-Disposition'] = f'attachment; filename="{slugify(fn) or fn}"'

        w = csv.writer(resp)
        w.writerow(['id', 'date', 'student_id', 'student_name', 'amount', 'method', 'status', 'term', 'reference', 'submitted_by', 'approved_by', 'receipt_number'])
        for p in qs:
            dt = p.received_at.isoformat(sep=' ', timespec='seconds') if p.received_at else ''
            term_lbl = f"T{p.term_number}/{p.academic_year}" if p.term_number and p.academic_year else ''
            w.writerow([
                p.id,
                dt,
                getattr(p.student, 'student_id', ''),
                f"{getattr(p.student, 'first_name', '')} {getattr(p.student, 'last_name', '')}".strip(),
                str(p.amount),
                p.method,
                p.status,
                term_lbl,
                p.reference or '',
                getattr(getattr(p, 'submitted_by', None), 'username', '') or '',
                getattr(getattr(p, 'approved_by', None), 'username', '') or '',
                p.receipt_number or '',
            ])
        return resp

    @action(detail=False, methods=['get'], url_path='mine', permission_classes=[permissions.IsAuthenticated])
    def mine(self, request):
        """
        Parent/student read-only payments history for their own account.
        """
        role = get_role(request.user)
        if role not in ['parent', 'student']:
            return Response({'detail': 'Only parent/student users can access this.'}, status=status.HTTP_403_FORBIDDEN)

        if role == 'student':
            stu, _, _ = get_student_scope(request.user)
            if not stu:
                return Response([])
            qs = Payment.objects.select_related('student', 'received_by').filter(student=stu).order_by('-received_at')[:120]
            return Response(PaymentSerializer(qs, many=True).data)

        phone = getattr(getattr(request.user, 'profile', None), 'phone_number', None)
        linked = list(StudentGuardianLink.objects.filter(parent_user=request.user, is_active=True).values_list('student_id', flat=True))
        kids = []
        if phone:
            kids += list(Student.objects.filter(Q(parent_phone=phone) | Q(parent_phone2=phone)).values_list('id', flat=True))
        kids += linked
        kids = list(set([int(k) for k in kids if str(k).isdigit()]))
        if not kids:
            return Response([])
        qs = Payment.objects.select_related('student', 'received_by').filter(student_id__in=list(kids)).order_by('-received_at')[:180]
        return Response(PaymentSerializer(qs, many=True).data)

    def perform_create(self, serializer):
        # Default: staff-created payments are immediately approved/received.
        payment = serializer.save(received_by=self.request.user)
        if payment.status in (None, '', 'pending'):
            payment.status = 'received'
        if payment.status in ('received', 'approved') and not payment.approved_at:
            payment.approved_by = self.request.user
            payment.approved_at = timezone.now()
        if payment.status in ('received', 'approved') and not payment.receipt_number:
            d = timezone.localdate()
            payment.receipt_number = _next_receipt_number(payment)
        payment.save(update_fields=['status', 'approved_by', 'approved_at', 'receipt_number', 'updated_at'])
        self._recompute_invoice(payment.student_id, payment.academic_year, payment.term_number)
        _refresh_finance_commitments(payment.student, payment.academic_year, payment.term_number)

        # In-app notifications (best-effort).
        try:
            # Finance staff get alerted about new payments.
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='New payment received',
                message=f"{payment.student.student_id} {payment.student.first_name} {payment.student.last_name} paid UGX {payment.amount} via {payment.method}.",
                link_page='finance',
                link_object_id=payment.id,
                student=payment.student,
                school_class=getattr(payment.student, 'current_class', None),
                meta={'payment_id': payment.id, 'method': payment.method, 'amount': str(payment.amount)},
            )

            # Parent + student portals get alerted (if accounts exist).
            phones = [payment.student.parent_phone, payment.student.parent_phone2]
            phones = [p for p in phones if p]
            if phones:
                for pu in User.objects.filter(profile__phone_number__in=phones).distinct():
                    notify_user(
                        pu,
                        category='finance',
                        title='Payment received',
                        message=f"We received UGX {payment.amount} for {payment.student.first_name} {payment.student.last_name}.",
                        link_page='finance',
                        link_object_id=payment.id,
                        student=payment.student,
                        school_class=getattr(payment.student, 'current_class', None),
                        meta={'payment_id': payment.id, 'amount': str(payment.amount)},
                    )
            su = User.objects.filter(username=payment.student.student_id).first()
            if su:
                notify_user(
                    su,
                    category='finance',
                    title='Payment received',
                    message=f"Payment of UGX {payment.amount} was recorded for your account.",
                    link_page='finance',
                    link_object_id=payment.id,
                    student=payment.student,
                    school_class=getattr(payment.student, 'current_class', None),
                    meta={'payment_id': payment.id, 'amount': str(payment.amount)},
                )
        except Exception:
            pass

    def perform_update(self, serializer):
        # If year/term/student changes, recompute both old and new invoices.
        before = self.get_object()
        is_submitted_payment_proof = self._is_submitted_payment_proof(before)
        if is_submitted_payment_proof and not self._can_manage_sensitive_payments(self.request.user):
            raise PermissionDenied('Only Bursar or Super Admin can edit submitted payment-proof records.')
        old_student_id = before.student_id
        old_year = before.academic_year
        old_term = before.term_number
        payment = serializer.save()
        self._recompute_invoice(old_student_id, old_year, old_term)
        self._recompute_invoice(payment.student_id, payment.academic_year, payment.term_number)
        old_student = Student.objects.filter(id=old_student_id).first() if old_student_id else None
        if old_student and old_year and old_term:
            _refresh_finance_commitments(old_student, old_year, old_term)
        _refresh_finance_commitments(payment.student, payment.academic_year, payment.term_number)

    def _recompute_invoice(self, student_id, academic_year, term_number):
        if not student_id or not academic_year or not term_number:
            return
        # Row-lock the invoice: two concurrent approvals/callbacks must not
        # publish stale totals or double-create the invoice row.
        with transaction.atomic():
            inv = Invoice.objects.select_for_update().filter(
                student_id=student_id, academic_year=academic_year, term_number=term_number
            ).first()
            if not inv:
                # Try to infer due from fee structure.
                stu = Student.objects.filter(id=student_id).select_related('current_class').first()
                due = Decimal('0')
                if stu and stu.current_class_id:
                    fs = FeeStructure.objects.filter(school_class_id=stu.current_class_id, year=academic_year, term=term_number).first()
                    if fs:
                        due = Decimal(str(fs.amount))
                    else:
                        # Fallback: use annual fee / 3 when fee structure row is missing.
                        try:
                            due = (Decimal(str(stu.current_class.annual_fee)) / Decimal('3')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        except Exception:
                            due = Decimal('0')
                inv, _created = Invoice.objects.get_or_create(
                    student_id=student_id, academic_year=academic_year, term_number=term_number,
                    defaults={'amount_due': due},
                )

            paid = Payment.objects.filter(
                student_id=student_id,
                academic_year=academic_year,
                term_number=term_number,
                status__in=['received', 'approved'],
            ).aggregate(s=Sum('amount'))['s'] or 0
            inv.amount_paid = paid
            inv.status = invoice_status_for(inv.amount_due, paid)
            inv.save()

    @action(detail=True, methods=['post'], url_path='reverse')
    def reverse(self, request, pk=None):
        if not self._can_manage_sensitive_payments(request.user):
            return Response({'detail': 'Only Bursar or Super Admin can reverse payments.'}, status=status.HTTP_403_FORBIDDEN)
        payment = self.get_object()
        payment.status = 'reversed'
        payment.save(update_fields=['status'])
        self._recompute_invoice(payment.student_id, payment.academic_year, payment.term_number)
        _refresh_finance_commitments(payment.student, payment.academic_year, payment.term_number)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYMENT_REVERSED',
            ip_address=get_client_ip(request),
            details=f'Payment {payment.id} reversed for student {payment.student.student_id}.',
        )
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Payment reversed',
                message=f"Payment {payment.id} was reversed for {payment.student.student_id}.",
                link_page='finance',
                link_object_id=payment.id,
                student=payment.student,
                school_class=getattr(payment.student, 'current_class', None),
                meta={'payment_id': payment.id, 'status': 'reversed'},
            )
        except Exception:
            pass
        return Response(PaymentSerializer(payment).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, pk=None):
        """
        Finance: approve a pending submitted bank payment after reviewing receipt.
        """
        p = self.get_object()
        proof_label = self._payment_proof_label(p.method)
        if not self._can_approve_bank_slips(request.user):
            return Response({'detail': 'Only Bursar or Super Admin can approve submitted bank-payment proofs.'}, status=status.HTTP_403_FORBIDDEN)
        if (p.method or '').lower() not in self.PROOF_PAYMENT_METHODS:
            return Response({'detail': 'Only submitted bank payment proofs can be approved here.'}, status=status.HTTP_400_BAD_REQUEST)
        if not p.receipt_image_url:
            return Response({'detail': f'Missing {proof_label} image.'}, status=status.HTTP_400_BAD_REQUEST)
        if p.status not in ['pending', 'rejected']:
            return Response({'detail': 'Only pending/rejected payments can be approved.'}, status=status.HTTP_400_BAD_REQUEST)
        review_notes = ((request.data or {}).get('review_notes') or '').strip()
        p.status = 'approved'
        p.approved_by = request.user
        p.approved_at = timezone.now()
        if review_notes:
            p.review_notes = review_notes
        if not p.receipt_number:
            d = timezone.localdate()
            p.receipt_number = _next_receipt_number(p)
        p.save(update_fields=['status', 'approved_by', 'approved_at', 'receipt_number', 'review_notes', 'updated_at'])
        self._recompute_invoice(p.student_id, p.academic_year, p.term_number)
        _refresh_finance_commitments(p.student, p.academic_year, p.term_number)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYMENT_APPROVED',
            ip_address=get_client_ip(request),
            details=f'Payment {p.id} approved for student {p.student.student_id}.',
        )
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title=f'{proof_label.title()} approved',
                message=f"{p.student.student_id} payment of UGX {p.amount} via {_payment_method_label(p.method)} was approved.",
                link_page='finance',
                link_object_id=p.id,
                student=p.student,
                school_class=getattr(p.student, 'current_class', None),
                meta={'payment_id': p.id, 'status': 'approved', 'method': p.method},
            )
        except Exception:
            pass
        return Response(PaymentSerializer(p).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='receipt', permission_classes=[permissions.IsAuthenticated])
    def receipt(self, request, pk=None):
        """
        Download/preview a PDF receipt.

        Finance users can access any receipt.
        Parent/student users can only access receipts for their own linked students.
        """
        p = self.get_object()
        role = get_role(request.user)
        if role in ['parent', 'student']:
            allowed = False
            if role == 'student':
                stu, _, _ = get_student_scope(request.user)
                allowed = bool(stu and p.student_id == stu.id)
            else:
                phone = getattr(getattr(request.user, 'profile', None), 'phone_number', None)
                linked = list(StudentGuardianLink.objects.filter(parent_user=request.user, is_active=True).values_list('student_id', flat=True))
                allowed = (p.student_id in linked) or (phone and phone in [p.student.parent_phone, p.student.parent_phone2])
            if not allowed:
                return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        # Ensure receipt number exists for printable receipts.
        if p.status in ('received', 'approved') and not p.receipt_number:
            d = timezone.localdate()
            p.receipt_number = _next_receipt_number(p)
            p.save(update_fields=['receipt_number', 'updated_at'])

        pdf_buffer = generate_payment_receipt_pdf(p)
        fn = f"receipt_{p.receipt_number or p.id}.pdf"
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    @action(detail=False, methods=['get'], url_path='day-close')
    def day_close(self, request):
        """Bursar end-of-day summary: totals per payment channel for one day,
        with the payment list so the desk can reconcile against physical cash,
        MoMo/Airtel statements and bank slips before closing."""
        from datetime import datetime as _dt, time as _time
        from django.db.models import F, Sum

        role = get_role(request.user)
        if role in ('parent', 'student'):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        d = (request.query_params.get('date') or '').strip()
        if d:
            try:
                day = timezone.localdate() if d == 'today' else _dt.strptime(d, '%Y-%m-%d').date()
            except Exception:
                return Response({'detail': 'Invalid date. Use YYYY-MM-DD or "today".'},
                                status=status.HTTP_400_BAD_REQUEST)
        else:
            day = timezone.localdate()

        day_start = timezone.make_aware(_dt.combine(day, _time.min))
        day_end = day_start + timedelta(days=1)
        qs = Payment.objects.filter(received_at__gte=day_start, received_at__lt=day_end)
        # Reversed/failed money never entered the drawer, so exclude it from totals
        # but keep a count so the bursar knows it happened.
        counted = qs.exclude(status__in=('reversed', 'failed', 'cancelled'))
        excluded_count = qs.filter(status__in=('reversed', 'failed', 'cancelled')).count()

        METHOD_LABELS = {
            'cash': 'Cash',
            'mtn_momo': 'MTN MoMo',
            'airtel_money': 'Airtel Money',
            'bank': 'Bank',
        }
        channels = []
        for key, label in METHOD_LABELS.items():
            rows = counted.filter(method=key)
            total = rows.aggregate(t=Sum('amount'))['t'] or 0
            channels.append({'method': key, 'label': label, 'total': str(total), 'count': rows.count()})

        payments = counted.order_by('received_at').values(
            'id', 'amount', 'method', 'status', 'receipt_number', 'reference', 'received_at',
            student_name=F('student__first_name'), student_last=F('student__last_name'),
            student_id_no=F('student__student_id'),
        )

        return Response({
            'date': str(day),
            'channels': channels,
            'grand_total': str(counted.aggregate(t=Sum('amount'))['t'] or 0),
            'count': counted.count(),
            'excluded_count': excluded_count,
            'payments': list(payments),
        })


    @action(detail=True, methods=['post'], url_path='reject')
    def reject(self, request, pk=None):
        p = self.get_object()
        proof_label = self._payment_proof_label(p.method)
        if not self._can_approve_bank_slips(request.user):
            return Response({'detail': 'Only Bursar or Super Admin can reject submitted bank-payment proofs.'}, status=status.HTTP_403_FORBIDDEN)
        if (p.method or '').lower() not in self.PROOF_PAYMENT_METHODS:
            return Response({'detail': 'Only submitted bank payment proofs can be rejected here.'}, status=status.HTTP_400_BAD_REQUEST)
        if not p.receipt_image_url:
            return Response({'detail': f'Missing {proof_label} image.'}, status=status.HTTP_400_BAD_REQUEST)
        if p.status not in ['pending']:
            return Response({'detail': 'Only pending payments can be rejected.'}, status=status.HTTP_400_BAD_REQUEST)
        data = request.data or {}
        reason = (data.get('reason') or '').strip()
        review_notes = (data.get('review_notes') or '').strip()
        p.status = 'rejected'
        if reason:
            p.notes = (p.notes or '') + (('\n' if p.notes else '') + f"Rejected: {reason}")
        if review_notes:
            p.review_notes = review_notes
        p.save(update_fields=['status', 'notes', 'review_notes', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYMENT_REJECTED',
            ip_address=get_client_ip(request),
            details=f'Payment {p.id} rejected for student {p.student.student_id}.',
        )
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title=f'{proof_label.title()} rejected',
                message=f"{p.student.student_id} payment of UGX {p.amount} via {_payment_method_label(p.method)} was rejected.",
                link_page='finance',
                link_object_id=p.id,
                student=p.student,
                school_class=getattr(p.student, 'current_class', None),
                meta={'payment_id': p.id, 'status': 'rejected', 'method': p.method},
            )
        except Exception:
            pass
        return Response(PaymentSerializer(p).data, status=status.HTTP_200_OK)


class PaymentSubmissionViewSet(viewsets.ViewSet):
    """
    Parent/Student payment intake:
    - bank slips stay manual and bursar-approved
    - mobile money requests are initiated against configured gateways
      and can later auto-post through callbacks or manual sync
    """
    permission_classes = [permissions.IsAuthenticated]
    PROOF_PAYMENT_METHODS = {'bank'}
    MOBILE_PAYMENT_METHODS = {'mtn_momo', 'airtel_money'}

    def _is_parent_of(self, user, student: Student) -> bool:
        try:
            role = get_role(user)
        except Exception:
            role = None
        if role != 'parent':
            return False
        try:
            if StudentGuardianLink.objects.filter(parent_user=user, student=student, is_active=True).exists():
                return True
        except Exception:
            pass
        ph = None
        try:
            ph = user.profile.phone_number
        except Exception:
            ph = None
        if not ph:
            return False
        return ph in [student.parent_phone, student.parent_phone2]

    def _submit_payment_proof(self, request, method: str):
        method = (method or '').strip().lower()
        role = get_role(request.user)
        if role not in ['parent', 'student']:
            return Response({'detail': 'Only parent/student can submit a bank payment slip.'}, status=status.HTTP_403_FORBIDDEN)
        if method not in self.PROOF_PAYMENT_METHODS:
            return Response({'detail': 'Unsupported bank payment method.'}, status=status.HTTP_400_BAD_REQUEST)

        student_id = (request.data or {}).get('student')
        amount = (request.data or {}).get('amount')
        academic_year = (request.data or {}).get('academic_year')
        term_number = (request.data or {}).get('term_number')
        receipt_image_url = (request.data or {}).get('receipt_image_url')
        reference = (request.data or {}).get('reference')
        purpose = ((request.data or {}).get('purpose') or '').strip()

        if not student_id or not amount or not receipt_image_url:
            return Response({'detail': 'student, amount, and receipt_image_url are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if isinstance(student_id, bool) or not str(student_id).strip().isdigit():
            return Response({'detail': 'student must be a valid student id.'}, status=status.HTTP_400_BAD_REQUEST)
        student_id = int(str(student_id).strip())
        amount = _parse_positive_amount(amount)
        if amount is None:
            return Response({'detail': 'amount must be a positive number.'}, status=status.HTTP_400_BAD_REQUEST)

        stu = Student.objects.filter(id=student_id).first()
        if not stu:
            return Response({'detail': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)

        if role == 'parent' and not self._is_parent_of(request.user, stu):
            return Response({'detail': 'This student is not linked to your parent account.'}, status=status.HTTP_403_FORBIDDEN)
        if role == 'student':
            own_student, _, _ = get_student_scope(request.user)
            if not own_student or own_student.id != stu.id:
                return Response({'detail': 'You can only submit a bank payment slip for your own account.'}, status=status.HTTP_403_FORBIDDEN)
        if not purpose:
            purpose = f"School fees for {stu.first_name} {stu.last_name} ({stu.student_id})"
            if str(term_number).isdigit() and str(academic_year).isdigit():
                purpose = f"{purpose} - Term {int(term_number)} {int(academic_year)}"

        p = Payment.objects.create(
            student=stu,
            amount=amount,
            method=method,
            reference=(reference or '').strip() or None,
            academic_year=int(academic_year) if str(academic_year).isdigit() else None,
            term_number=int(term_number) if str(term_number).isdigit() else None,
            status='pending',
            receipt_image_url=str(receipt_image_url).strip(),
            notes=purpose,
            received_by=None,
            submitted_by=request.user,
        )

        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Payment pending approval',
                message=f"{stu.student_id} submitted {_payment_method_label(method)} proof for UGX {p.amount}.",
                link_page='finance',
                link_object_id=p.id,
                student=stu,
                school_class=getattr(stu, 'current_class', None),
                meta={'payment_id': p.id, 'status': 'pending', 'method': method},
            )
        except Exception:
            pass

        return Response(PaymentSerializer(p).data, status=status.HTTP_201_CREATED)

    def _mobile_callback_url(self, request, method: str, cred):
        extra = getattr(cred, 'extra_data', None) or {}
        configured = (extra.get('callback_url') or '').strip()
        if configured:
            return configured
        suffix = 'mtn' if method == 'mtn_momo' else 'airtel'
        return request.build_absolute_uri(f'/api/payment-submissions/mobile-callback/{suffix}/')

    def _mobile_credential(self, method: str):
        return get_active_api_credential(method) or APICredential.objects.filter(service_name=method, is_active=True).first()

    def _mtn_access_token(self, cred):
        x = cred.extra_data or {}
        api_user = (cred.client_id or '').strip()
        api_secret = (cred.client_secret or '').strip()
        subscription_key = (cred.api_key or '').strip()
        environment = (x.get('environment') or 'sandbox').strip().lower()
        product = (x.get('product') or 'collection').strip().lower() or 'collection'
        base_url = (x.get('base_url') or '').strip().rstrip('/') or 'https://sandbox.momodeveloper.mtn.com'
        token_path = (x.get('token_path') or f'/{product}/token/').strip()
        if not token_path.startswith('/'):
            token_path = '/' + token_path
        auth_value = base64.b64encode(f'{api_user}:{api_secret}'.encode('utf-8')).decode('ascii')
        headers = {
            'Authorization': f'Basic {auth_value}',
            'Ocp-Apim-Subscription-Key': subscription_key,
            'Accept': 'application/json',
        }
        if environment:
            headers['X-Target-Environment'] = environment
        r = requests.post(f'{base_url}{token_path}', headers=headers, timeout=12)
        payload = {}
        try:
            payload = r.json() if r.content else {}
        except Exception:
            payload = {}
        token = payload.get('access_token') or ((payload.get('data') or {}).get('access_token') if isinstance(payload.get('data'), dict) else None)
        if r.status_code != 200 or not token:
            raise ValidationError(f"MTN token request failed: {payload or r.text}")
        return token, {'environment': environment, 'base_url': base_url, 'product': product, 'subscription_key': subscription_key}

    def _airtel_access_token(self, cred):
        x = cred.extra_data or {}
        client_id = (cred.client_id or '').strip()
        client_secret = (cred.client_secret or '').strip()
        api_key = (cred.api_key or '').strip()
        base_url = (x.get('base_url') or '').strip().rstrip('/')
        token_url = (x.get('token_url') or '').strip() or (base_url + '/auth/oauth2/token' if base_url else '')
        auth_style = (x.get('auth_style') or 'body').strip().lower()
        payload_format = (x.get('payload_format') or 'json').strip().lower()
        grant_type = (x.get('grant_type') or 'client_credentials').strip() or 'client_credentials'
        country = (x.get('country') or 'UG').strip()
        currency = (x.get('currency') or 'UGX').strip()
        headers = {'Accept': 'application/json'}
        body = {'grant_type': grant_type}
        if auth_style == 'basic':
            auth_value = base64.b64encode(f'{client_id}:{client_secret}'.encode('utf-8')).decode('ascii')
            headers['Authorization'] = f'Basic {auth_value}'
            if api_key:
                body['api_key'] = api_key
        else:
            body.update({'client_id': client_id, 'client_secret': client_secret})
            if api_key:
                body['api_key'] = api_key
        if country:
            headers['X-Country'] = country
        if currency:
            headers['X-Currency'] = currency
        if payload_format == 'form':
            r = requests.post(token_url, data=body, headers=headers, timeout=12)
        else:
            headers['Content-Type'] = 'application/json'
            r = requests.post(token_url, json=body, headers=headers, timeout=12)
        payload = {}
        try:
            payload = r.json() if r.content else {}
        except Exception:
            payload = {}
        token = payload.get('access_token') or ((payload.get('data') or {}).get('access_token') if isinstance(payload.get('data'), dict) else None)
        if not (200 <= r.status_code < 300) or not token:
            raise ValidationError(f"Airtel token request failed: {payload or r.text}")
        return token, {'base_url': base_url, 'country': country, 'currency': currency, 'api_key': api_key}

    def _mark_mobile_payment_received(self, payment, payload=None, provider_status='successful'):
        if payment.status == 'received':
            # Idempotent: replayed callbacks/syncs must not re-notify or re-credit.
            return payment
        payment.status = 'received'
        payment.provider_status = provider_status
        payment.provider_payload = payload or {}
        payment.approved_at = payment.approved_at or timezone.now()
        if not payment.receipt_number:
            payment.receipt_number = _next_receipt_number(payment)
        payment.save(update_fields=['status', 'provider_status', 'provider_payload', 'approved_at', 'receipt_number', 'updated_at'])
        PaymentViewSet()._recompute_invoice(payment.student_id, payment.academic_year, payment.term_number)
        _refresh_finance_commitments(payment.student, payment.academic_year, payment.term_number)
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Mobile payment received',
                message=f"{payment.student.student_id} {payment.student.first_name} {payment.student.last_name} paid UGX {payment.amount} via {_payment_method_label(payment.method)}.",
                link_page='finance',
                link_object_id=payment.id,
                student=payment.student,
                school_class=getattr(payment.student, 'current_class', None),
                meta={'payment_id': payment.id, 'method': payment.method, 'amount': str(payment.amount), 'provider_status': provider_status},
            )
        except Exception:
            pass
        return payment

    def _mark_mobile_payment_failed(self, payment, payload=None, provider_status='failed'):
        payment.status = 'rejected'
        payment.provider_status = provider_status
        payment.provider_payload = payload or {}
        payment.save(update_fields=['status', 'provider_status', 'provider_payload', 'updated_at'])
        return payment

    def _resolve_mobile_payment(self, gateway_reference=None, provider_reference=None):
        # SECURITY: resolve ONLY by the provider-generated gateway reference.
        # Payment.reference is user-controlled (parent-supplied receipt note) and
        # must never be trusted to route an unauthenticated provider callback.
        if gateway_reference:
            return Payment.objects.filter(gateway_reference=gateway_reference).first()
        return None

    def _mobile_callback_secret_ok(self, request, method):
        """Verify the provider callback shared secret (constant-time).
        Configured per credential (extra_data.callback_secret) with a
        settings-level MOBILE_CALLBACK_SECRET fallback."""
        expected = ''
        try:
            cred = self._mobile_credential(method)
            expected = str(((cred.extra_data or {}).get('callback_secret') if cred else '') or '').strip()
        except Exception:
            expected = ''
        if not expected:
            expected = str(getattr(settings, 'MOBILE_CALLBACK_SECRET', '') or '').strip()
        if not expected:
            return False, 'Mobile-money callbacks are not configured with a shared secret yet.'
        provided = request.headers.get('X-Callback-Secret') or (request.query_params.get('secret') or '')
        import hmac as _hmac
        return _hmac.compare_digest(str(provided), expected), None

    def _mobile_payment_audit_meta(self, request, payment, phone):
        student = payment.student
        role = get_role(request.user)
        payer_name = f"{getattr(request.user, 'first_name', '')} {getattr(request.user, 'last_name', '')}".strip()
        purpose = f"School fees for {student.first_name} {student.last_name} ({student.student_id})"
        if payment.term_number and payment.academic_year:
            purpose = f"{purpose} - Term {payment.term_number} {payment.academic_year}"
        return {
            'payer_role': role,
            'payer_user_id': request.user.id,
            'payer_username': request.user.username,
            'payer_name': payer_name,
            'phone_number': phone,
            'selected_student_id': student.id,
            'selected_student_system_id': student.student_id,
            'selected_student_name': f"{student.first_name} {student.last_name}".strip(),
            'academic_year': payment.academic_year,
            'term_number': payment.term_number,
            'purpose': purpose,
        }

    def _initiate_mtn_payment(self, request, payment, phone, cred):
        token, meta = self._mtn_access_token(cred)
        x = cred.extra_data or {}
        request_path = (x.get('request_to_pay_path') or '/collection/v1_0/requesttopay').strip()
        if not request_path.startswith('/'):
            request_path = '/' + request_path
        status_path_template = (x.get('status_path_template') or '/collection/v1_0/requesttopay/{reference_id}').strip()
        callback_url = self._mobile_callback_url(request, 'mtn_momo', cred)
        headers = {
            'Authorization': f'Bearer {token}',
            'Ocp-Apim-Subscription-Key': meta['subscription_key'],
            'X-Reference-Id': payment.gateway_reference,
            'X-Target-Environment': meta['environment'],
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        body = {
            'amount': str(payment.amount),
            'currency': (x.get('currency') or 'UGX').strip() or 'UGX',
            'externalId': payment.reference or payment.gateway_reference,
            'payer': {'partyIdType': 'MSISDN', 'partyId': phone},
            'payerMessage': f'Bitende fees {payment.student.student_id}',
            'payeeNote': f'Term {payment.term_number or "-"} {payment.academic_year or "-"}',
        }
        r = requests.post(f"{meta['base_url']}{request_path}", json=body, headers=headers, timeout=15)
        payload = {}
        meta_payload = self._mobile_payment_audit_meta(request, payment, phone)
        try:
            payload = r.json() if r.content else {}
        except Exception:
            payload = {}
        payment.provider_payload = {
            'initiation': payload,
            'callback_url': callback_url,
            'status_path_template': status_path_template,
            'phone_number': phone,
            'audit': meta_payload,
        }
        payment.provider_status = 'pending'
        if not payment.notes:
            payment.notes = meta_payload['purpose']
        payment.save(update_fields=['provider_payload', 'provider_status', 'notes', 'updated_at'])
        if r.status_code not in (200, 201, 202):
            self._mark_mobile_payment_failed(payment, payload, f'http_{r.status_code}')
            raise ValidationError(f"MTN request-to-pay failed: {payload or r.text}")
        return {'detail': 'MTN mobile-money payment request sent.', 'payment': PaymentSerializer(payment).data, 'provider_response': payload}

    def _initiate_airtel_payment(self, request, payment, phone, cred):
        token, meta = self._airtel_access_token(cred)
        x = cred.extra_data or {}
        request_url = (x.get('request_url') or '').strip()
        if not request_url:
            base_url = meta.get('base_url') or (x.get('base_url') or '').strip().rstrip('/')
            request_path = (x.get('request_path') or '/merchant/v1/payments/').strip()
            if not request_path.startswith('/'):
                request_path = '/' + request_path
            request_url = f'{base_url}{request_path}'
        callback_url = self._mobile_callback_url(request, 'airtel_money', cred)
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'Content-Type': 'application/json',
        }
        if meta.get('country'):
            headers['X-Country'] = meta['country']
        if meta.get('currency'):
            headers['X-Currency'] = meta['currency']
        if meta.get('api_key'):
            headers['x-api-key'] = meta['api_key']
        body = {
            'reference': payment.gateway_reference,
            'subscriber': {
                'country': meta.get('country') or 'UG',
                'currency': meta.get('currency') or 'UGX',
                'msisdn': phone,
            },
            'transaction': {
                'amount': str(payment.amount),
                'country': meta.get('country') or 'UG',
                'currency': meta.get('currency') or 'UGX',
                'id': payment.gateway_reference,
            },
            'callback_url': callback_url,
        }
        r = requests.post(request_url, json=body, headers=headers, timeout=15)
        payload = {}
        meta_payload = self._mobile_payment_audit_meta(request, payment, phone)
        try:
            payload = r.json() if r.content else {}
        except Exception:
            payload = {}
        payment.provider_payload = {
            'initiation': payload,
            'callback_url': callback_url,
            'request_url': request_url,
            'phone_number': phone,
            'audit': meta_payload,
        }
        payment.provider_status = 'pending'
        if not payment.notes:
            payment.notes = meta_payload['purpose']
        payment.save(update_fields=['provider_payload', 'provider_status', 'notes', 'updated_at'])
        if r.status_code not in (200, 201, 202):
            self._mark_mobile_payment_failed(payment, payload, f'http_{r.status_code}')
            raise ValidationError(f"Airtel payment request failed: {payload or r.text}")
        return {'detail': 'Airtel mobile-money payment request sent.', 'payment': PaymentSerializer(payment).data, 'provider_response': payload}

    def _sync_mobile_payment_status(self, payment):
        method = (payment.method or '').strip().lower()
        if method == 'mtn_momo':
            cred = self._mobile_credential(method)
            token, meta = self._mtn_access_token(cred)
            stored = payment.provider_payload or {}
            status_path_template = ((stored.get('status_path_template') if isinstance(stored, dict) else None) or '/collection/v1_0/requesttopay/{reference_id}').strip()
            status_path = status_path_template.replace('{reference_id}', payment.gateway_reference or '')
            headers = {
                'Authorization': f'Bearer {token}',
                'Ocp-Apim-Subscription-Key': meta['subscription_key'],
                'X-Target-Environment': meta['environment'],
                'Accept': 'application/json',
            }
            r = requests.get(f"{meta['base_url']}{status_path}", headers=headers, timeout=12)
            payload = {}
            try:
                payload = r.json() if r.content else {}
            except Exception:
                payload = {}
            status_value = payload.get('status') or payload.get('financialTransactionStatus') or payload.get('reason')
            if _mobile_provider_success(status_value):
                self._mark_mobile_payment_received(payment, payload, str(status_value or 'successful'))
            elif _mobile_provider_failure(status_value):
                self._mark_mobile_payment_failed(payment, payload, str(status_value or 'failed'))
            else:
                payment.provider_status = str(status_value or 'pending')
                payment.provider_payload = payload
                payment.save(update_fields=['provider_status', 'provider_payload', 'updated_at'])
            return payment

        if method == 'airtel_money':
            cred = self._mobile_credential(method)
            token, meta = self._airtel_access_token(cred)
            x = cred.extra_data or {}
            status_url = (x.get('status_url_template') or '').strip()
            if status_url:
                status_url = status_url.replace('{reference_id}', payment.gateway_reference or '')
            else:
                base_url = meta.get('base_url') or (x.get('base_url') or '').strip().rstrip('/')
                status_url = f"{base_url}/standard/v1/payments/{payment.gateway_reference or ''}"
            headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}
            if meta.get('country'):
                headers['X-Country'] = meta['country']
            if meta.get('currency'):
                headers['X-Currency'] = meta['currency']
            if meta.get('api_key'):
                headers['x-api-key'] = meta['api_key']
            r = requests.get(status_url, headers=headers, timeout=12)
            payload = {}
            try:
                payload = r.json() if r.content else {}
            except Exception:
                payload = {}
            data_node = payload.get('data') if isinstance(payload.get('data'), dict) else {}
            txn = data_node.get('transaction') if isinstance(data_node.get('transaction'), dict) else {}
            status_value = payload.get('status') or txn.get('status') or data_node.get('status')
            if _mobile_provider_success(status_value):
                self._mark_mobile_payment_received(payment, payload, str(status_value or 'successful'))
            elif _mobile_provider_failure(status_value):
                self._mark_mobile_payment_failed(payment, payload, str(status_value or 'failed'))
            else:
                payment.provider_status = str(status_value or 'pending')
                payment.provider_payload = payload
                payment.save(update_fields=['provider_status', 'provider_payload', 'updated_at'])
            return payment

        return payment

    @action(detail=False, methods=['post'], url_path='proof')
    def proof(self, request):
        return self._submit_payment_proof(request, (request.data or {}).get('method'))

    @action(detail=False, methods=['post'], url_path='bank-slip')
    def bank_slip(self, request):
        return self._submit_payment_proof(request, 'bank')

    @action(detail=False, methods=['post'], url_path='mobile-initiate')
    def mobile_initiate(self, request):
        role = get_role(request.user)
        if role not in ['parent', 'student']:
            return Response({'detail': 'Only parent/student users can start a mobile payment.'}, status=status.HTTP_403_FORBIDDEN)
        data = request.data or {}
        method = (data.get('method') or '').strip().lower()
        if method not in self.MOBILE_PAYMENT_METHODS:
            return Response({'detail': 'Unsupported mobile payment method.'}, status=status.HTTP_400_BAD_REQUEST)
        student_id = data.get('student')
        amount = data.get('amount')
        academic_year = data.get('academic_year')
        term_number = data.get('term_number')
        phone = _normalize_msisdn(data.get('phone_number'))
        if not student_id or not amount or not phone:
            return Response({'detail': 'student, amount, and phone_number are required.'}, status=status.HTTP_400_BAD_REQUEST)
        if isinstance(student_id, bool) or not str(student_id).strip().isdigit():
            return Response({'detail': 'student must be a valid student id.'}, status=status.HTTP_400_BAD_REQUEST)
        student_id = int(str(student_id).strip())
        amount = _parse_positive_amount(amount)
        if amount is None:
            return Response({'detail': 'amount must be a positive number.'}, status=status.HTTP_400_BAD_REQUEST)
        stu = Student.objects.filter(id=student_id).first()
        if not stu:
            return Response({'detail': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)
        if role == 'parent' and not self._is_parent_of(request.user, stu):
            return Response({'detail': 'This student is not linked to your parent account.'}, status=status.HTTP_403_FORBIDDEN)
        if role == 'student':
            own_student, _, _ = get_student_scope(request.user)
            if not own_student or own_student.id != stu.id:
                return Response({'detail': 'You can only start a mobile payment for your own account.'}, status=status.HTTP_403_FORBIDDEN)
        cred = self._mobile_credential(method)
        if not cred:
            return Response({'detail': f'No active {_payment_method_label(method)} credential is configured yet. Ask the super admin to finish API Credentials setup.'}, status=status.HTTP_400_BAD_REQUEST)
        gateway_reference = f"{method.upper()}-{uuid.uuid4().hex[:24]}"
        payment = Payment.objects.create(
            student=stu,
            amount=amount,
            method=method,
            reference=(data.get('reference') or '').strip() or gateway_reference,
            gateway_reference=gateway_reference,
            provider_name=method,
            provider_status='initiated',
            provider_payload={},
            academic_year=int(academic_year) if str(academic_year).isdigit() else None,
            term_number=int(term_number) if str(term_number).isdigit() else None,
            notes=(data.get('purpose') or '').strip() or None,
            status='pending',
            received_by=None,
            submitted_by=request.user,
        )
        try:
            if method == 'mtn_momo':
                result = self._initiate_mtn_payment(request, payment, phone, cred)
            else:
                result = self._initiate_airtel_payment(request, payment, phone, cred)
        except ValidationError as e:
            return Response({'detail': str(e), 'payment': PaymentSerializer(payment).data}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        except Exception as e:
            self._mark_mobile_payment_failed(payment, {'error': str(e)}, 'error')
            return Response({'detail': f'Mobile payment request failed: {e}', 'payment': PaymentSerializer(payment).data}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response(result, status=status.HTTP_202_ACCEPTED)

    @action(detail=False, methods=['post'], url_path='mobile-sync')
    def mobile_sync(self, request):
        payment_id = (request.data or {}).get('payment')
        payment = Payment.objects.filter(id=payment_id, method__in=list(self.MOBILE_PAYMENT_METHODS)).select_related('student').first()
        if not payment:
            return Response({'detail': 'Mobile payment not found.'}, status=status.HTTP_404_NOT_FOUND)
        role = get_role(request.user)
        if role == 'parent' and not self._is_parent_of(request.user, payment.student):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if role == 'student':
            own_student, _, _ = get_student_scope(request.user)
            if not own_student or own_student.id != payment.student_id:
                return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        if role not in ['parent', 'student', 'bursar', 'superadmin'] and not is_admin_role(role):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            payment = self._sync_mobile_payment_status(payment)
        except Exception as e:
            return Response({'detail': f'Could not sync payment right now: {e}'}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)
        return Response(PaymentSerializer(payment).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='mobile-callback/mtn', permission_classes=[permissions.AllowAny])
    def mobile_callback_mtn(self, request):
        payload = request.data or {}
        gateway_reference = request.headers.get('X-Reference-Id') or payload.get('referenceId') or payload.get('reference_id')
        return self._process_mobile_callback(
            request, 'mtn_momo', gateway_reference, payload,
            status_value=payload.get('status') or payload.get('financialTransactionStatus') or payload.get('reason'),
        )

    @action(detail=False, methods=['post'], url_path='mobile-callback/airtel', permission_classes=[permissions.AllowAny])
    def mobile_callback_airtel(self, request):
        payload = request.data or {}
        txn = payload.get('transaction') if isinstance(payload.get('transaction'), dict) else {}
        data_node = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        txn = txn or (data_node.get('transaction') if isinstance(data_node.get('transaction'), dict) else {})
        gateway_reference = payload.get('reference') or payload.get('txn_id') or txn.get('id') or payload.get('transaction_id')
        return self._process_mobile_callback(
            request, 'airtel_money', gateway_reference, payload,
            status_value=payload.get('status') or txn.get('status') or data_node.get('status'),
        )

    def _process_mobile_callback(self, request, expected_method, gateway_reference, payload, status_value):
        """Unauthenticated provider callback handler.
        Safety chain: shared-secret gate -> resolve by gateway reference only ->
        method match -> idempotency -> VERIFY WITH PROVIDER before crediting.
        The callback body is treated as a trigger, never as proof of payment."""
        ip = get_client_ip(request)
        payment = self._resolve_mobile_payment(gateway_reference=gateway_reference)
        if not payment or (payment.method or '').strip().lower() != expected_method:
            SecurityAuditLog.objects.create(
                event_type='MOBILE_CALLBACK_UNMATCHED',
                ip_address=ip,
                details=f'Callback for {expected_method} did not match any payment (ref={gateway_reference}).',
            )
            return Response({'detail': 'Payment not found.'}, status=status.HTTP_404_NOT_FOUND)

        secret_ok, secret_err = self._mobile_callback_secret_ok(request, expected_method)
        if not secret_ok:
            SecurityAuditLog.objects.create(
                user=payment.submitted_by,
                event_type='MOBILE_CALLBACK_REJECTED',
                ip_address=ip,
                details=f'Callback secret missing or invalid for payment {payment.id} ({expected_method}).',
            )
            return Response({'detail': secret_err or 'Invalid callback credentials.'}, status=status.HTTP_401_UNAUTHORIZED)

        if payment.status in ('received', 'approved', 'rejected'):
            # Already final; ack the provider without re-processing.
            return Response({'ok': True, 'status': payment.status}, status=status.HTTP_200_OK)

        # Verify with the provider API before touching money state.
        try:
            payment = self._sync_mobile_payment_status(payment)
            return Response({'ok': True, 'status': payment.status}, status=status.HTTP_200_OK)
        except Exception as e:
            # Could not verify (network/provider down). Record the notification and
            # alert finance; the payment stays pending until verified or manually approved.
            payment.provider_status = 'callback_pending_verification'
            payment.provider_payload = {'callback': payload, 'sync_error': str(e)}
            payment.save(update_fields=['provider_status', 'provider_payload', 'updated_at'])
            try:
                notify_roles(
                    ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                    category='finance',
                    title='Mobile callback needs verification',
                    message=f"Payment {payment.id} ({payment.gateway_reference}) received a provider callback but verification failed. Verify manually before crediting.",
                    link_page='finance',
                    link_object_id=payment.id,
                    student=payment.student,
                )
            except Exception:
                pass
            return Response({'ok': True, 'status': 'pending_verification'}, status=status.HTTP_200_OK)


class InvoiceViewSet(viewsets.ModelViewSet):
    queryset = Invoice.objects.select_related('student').all().order_by('-academic_year', '-term_number', 'student__student_id')
    serializer_class = InvoiceSerializer
    permission_classes = [IsFinanceUser]

    def _can_manage_results_hold(self, user) -> bool:
        role = get_role(user)
        return bool(user and user.is_authenticated and (user.is_superuser or role in ['superadmin', 'bursar', 'headteacher', 'admin']))

    def get_permissions(self):
        if self.action == 'mine':
            return [permissions.IsAuthenticated()]
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        status_v = (self.request.query_params.get('status') or '').strip()
        year = (self.request.query_params.get('year') or '').strip()
        term = (self.request.query_params.get('term') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()
        if status_v:
            qs = qs.filter(status=status_v)
        if year.isdigit():
            qs = qs.filter(academic_year=int(year))
        if term.isdigit():
            qs = qs.filter(term_number=int(term))
        if q:
            qs = qs.filter(
                Q(student__student_id__icontains=q)
                | Q(student__first_name__icontains=q)
                | Q(student__last_name__icontains=q)
            )
        return qs

    @action(detail=False, methods=['get'], url_path='mine', permission_classes=[permissions.IsAuthenticated])
    def mine(self, request):
        """
        Parent/student fee breakdown for the active term:
        base fee (invoice/fee structure) + additional class charges + paid + balance.
        """
        role = get_role(request.user)
        if role not in ['parent', 'student']:
            return Response({'detail': 'Only parent/student users can access this.'}, status=status.HTTP_403_FORBIDDEN)

        active_term = _current_term()
        if not active_term:
            return Response({'term': None, 'students': []})
        year = int(active_term.academic_year)
        term = int(active_term.term_number)

        def compute_for_student(stu):
            if not stu or not stu.current_class_id:
                return {
                    'student': StudentSerializer(stu).data if stu else None,
                    'academic_year': year,
                    'term_number': term,
                    'base_due': 0,
                    'extras_total': 0,
                    'total_due': 0,
                    'paid': 0,
                    'balance': 0,
                    'opening_balance': 0,
                    'arrears_brought_forward': 0,
                    'credit_brought_forward': 0,
                    'closing_balance': 0,
                    'charge_items': [],
                }

            opening = _opening_balance_before_term(stu, year, term)
            base_due = _base_due_for_term(stu, year, term)
            paid_in_term = _payments_for_term(stu, year, term)

            sec = (stu.section or '').strip().upper()
            cq = ClassCharge.objects.filter(
                school_class_id=stu.current_class_id,
                is_active=True,
                is_published=True,
            ).filter(Q(section__isnull=True) | Q(section='') | Q(section=sec)).filter(
                Q(academic_year__isnull=True) | Q(academic_year=year)
            ).filter(
                Q(term_number__isnull=True) | Q(term_number=term)
            ).order_by('due_date', 'title')
            items = ClassChargeSerializer(cq, many=True).data
            extras_total = sum([Decimal(str(c.get('amount') or 0)) for c in items], Decimal('0.00'))
            adj_now = _adjustments_for_term(stu, year, term)
            term_due = (base_due + extras_total + Decimal(str(adj_now))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

            credit_bf = opening if opening > 0 else Decimal('0.00')
            arrears_bf = (-opening) if opening < 0 else Decimal('0.00')
            total_to_settle = (term_due + arrears_bf).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            available = (credit_bf + Decimal(str(paid_in_term or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_applied = min(available, total_to_settle)
            balance = (total_to_settle - paid_applied).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            closing = (available - total_to_settle).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

            return {
                'student': StudentSerializer(stu).data,
                'academic_year': year,
                'term_number': term,
                'base_due': str(base_due),
                'extras_total': str(extras_total),
                'adjustments_total': str(Decimal(str(adj_now)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'total_due': str(total_to_settle),
                'paid': str(paid_applied),
                'balance': str(balance if balance > 0 else Decimal('0.00')),
                'opening_balance': str(opening),
                'arrears_brought_forward': str(arrears_bf),
                'credit_brought_forward': str(credit_bf),
                'closing_balance': str(closing),
                'charge_items': items,
            }

        if role == 'student':
            stu, _, _ = get_student_scope(request.user)
            if not stu:
                return Response({'term': AcademicTermSerializer(active_term).data, 'students': []})
            return Response({'term': AcademicTermSerializer(active_term).data, 'students': [compute_for_student(stu)]})

        phone = getattr(getattr(request.user, 'profile', None), 'phone_number', None)
        linked_ids = list(StudentGuardianLink.objects.filter(parent_user=request.user, is_active=True).values_list('student_id', flat=True))
        if not phone and not linked_ids:
            return Response({'term': AcademicTermSerializer(active_term).data, 'students': []})
        q = Q(id__in=linked_ids)
        if phone:
            q = q | Q(parent_phone=phone) | Q(parent_phone2=phone)
        kids = Student.objects.select_related('current_class').filter(q).order_by('current_class__level', 'section', 'student_id')
        return Response({'term': AcademicTermSerializer(active_term).data, 'students': [compute_for_student(s) for s in kids]})

    @action(detail=False, methods=['get'], url_path='statement', permission_classes=[permissions.IsAuthenticated])
    def statement(self, request):
        """
        Download a per-student fee statement PDF for an academic year.

        Query params:
          - student: Student.id (required)
          - year: academic year (required)

        Finance users can request any student.
        Parent/student users can only request linked students.
        """
        student_q = (request.query_params.get('student') or '').strip()
        year_q = (request.query_params.get('year') or '').strip()
        if not (student_q.isdigit() and year_q.isdigit()):
            return Response({'detail': 'student and year are required.'}, status=status.HTTP_400_BAD_REQUEST)
        student_id = int(student_q)
        year = int(year_q)

        stu = Student.objects.select_related('current_class').filter(id=student_id).first()
        if not stu:
            return Response({'detail': 'Student not found.'}, status=status.HTTP_404_NOT_FOUND)

        role = get_role(request.user)
        is_fin = IsFinanceUser().has_permission(request, self) or (role in ['superadmin', 'bursar'] or is_admin_role(role))
        if not is_fin:
            if role == 'student':
                ss, _, _ = get_student_scope(request.user)
                if not ss or ss.id != stu.id:
                    return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
            elif role == 'parent':
                phone = getattr(getattr(request.user, 'profile', None), 'phone_number', None)
                linked = list(StudentGuardianLink.objects.filter(parent_user=request.user, is_active=True).values_list('student_id', flat=True))
                ok = (stu.id in linked) or (phone and phone in [stu.parent_phone, stu.parent_phone2])
                if not ok:
                    return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
            else:
                return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        opening = _opening_balance_before_term(stu, year, 1)
        terms = []
        for tm in [1, 2, 3]:
            term_due = (_base_due_for_term(stu, year, tm) + _class_extras_for_term(stu, year, tm) + _adjustments_for_term(stu, year, tm)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_now = _payments_for_term(stu, year, tm)

            credit_bf = opening if opening > 0 else Decimal('0.00')
            arrears_bf = (-opening) if opening < 0 else Decimal('0.00')
            total_to_settle = (term_due + arrears_bf).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            available = (credit_bf + paid_now).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_applied = min(available, total_to_settle)
            balance_due = (total_to_settle - paid_applied).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            closing = (available - total_to_settle).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

            terms.append({
                'term_number': tm,
                'opening_balance': str(opening),
                'term_due': str(term_due),
                'adjustments_total': str(_adjustments_for_term(stu, year, tm)),
                'paid_in_term': str(paid_now),
                'paid_applied': str(paid_applied),
                'balance_due': str(balance_due),
                'closing_balance': str(closing),
            })
            opening = closing

        pdf_buffer = generate_fee_statement_pdf(stu, year, terms)
        fn = f"statement_{stu.student_id}_{year}.pdf"
        return FileResponse(pdf_buffer, as_attachment=False, filename=fn, content_type='application/pdf')

    def perform_update(self, serializer):
        inv = serializer.save()
        # After changing amount_due, re-evaluate status.
        if inv.amount_due <= 0:
            inv.status = 'paid' if inv.amount_paid > 0 else 'unpaid'
        elif inv.amount_paid <= 0:
            inv.status = 'unpaid'
        elif inv.amount_paid < inv.amount_due:
            inv.status = 'partial'
        else:
            inv.status = 'paid'
        inv.save()
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='INVOICE_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Invoice updated for {inv.student.student_id} T{inv.term_number}/{inv.academic_year}.',
        )

    @action(detail=False, methods=['get'], url_path='ledger')
    def ledger(self, request):
        """
        Staff finance dashboard helper.
        Computes a per-student ledger for the given year/term:
        - opening balance (credit +, arrears -) from prior terms within the same academic year
        - term due (base fee + class charges)
        - paid applied (opening credit + payments this term, capped by total due incl arrears)
        - balance due and closing balance (credit/arrears) for carry-forward
        """
        role = get_role(request.user)
        if not (role in ['superadmin', 'bursar'] or is_admin_role(role)):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        year_q = (request.query_params.get('year') or '').strip()
        term_q = (request.query_params.get('term') or '').strip()
        if not (year_q.isdigit() and term_q.isdigit()):
            return Response({'detail': 'year and term are required.'}, status=status.HTTP_400_BAD_REQUEST)
        year = int(year_q)
        term = int(term_q)
        if term not in [1, 2, 3]:
            return Response({'detail': 'term must be 1..3.'}, status=status.HTTP_400_BAD_REQUEST)

        out = []
        students = Student.objects.select_related('current_class').all()
        for stu in students:
            inv_now = Invoice.objects.filter(student=stu, academic_year=year, term_number=term).first()
            opening = _opening_balance_before_term(stu, year, term)
            adj_now = _adjustments_for_term(stu, year, term)
            term_due = (_base_due_for_term(stu, year, term) + _class_extras_for_term(stu, year, term) + adj_now).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_now = _payments_for_term(stu, year, term)

            credit_bf = opening if opening > 0 else Decimal('0.00')
            arrears_bf = (-opening) if opening < 0 else Decimal('0.00')
            total_to_settle = (term_due + arrears_bf).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            available = (credit_bf + paid_now).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_applied = min(available, total_to_settle)
            balance_due = (total_to_settle - paid_applied).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            closing = (available - total_to_settle).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

            if balance_due <= Decimal('0.00'):
                status_s = 'paid'
            elif paid_applied > Decimal('0.00'):
                status_s = 'partial'
            else:
                status_s = 'unpaid'

            out.append({
                'student_id': stu.id,
                'student_system_id': stu.student_id,
                'student_name': f"{stu.first_name} {stu.last_name}".strip(),
                'class_level': getattr(stu.current_class, 'level', None),
                'section': (stu.section or '').strip(),
                'year': year,
                'term': term,
                'invoice_id': inv_now.id if inv_now else None,
                'results_blocked': bool(getattr(inv_now, 'results_blocked', False)) if inv_now else False,
                'results_block_reason': getattr(inv_now, 'results_block_reason', None) if inv_now else None,
                'opening_balance': str(opening),
                'credit_brought_forward': str(credit_bf),
                'arrears_brought_forward': str(arrears_bf),
                'term_due': str(term_due),
                'adjustments_total': str(adj_now),
                'paid_in_term': str(paid_now),
                'paid_applied': str(paid_applied),
                'balance_due': str(balance_due),
                'closing_balance': str(closing),
                'status': status_s,
            })

        return Response({'year': year, 'term': term, 'students': out})

    @action(detail=True, methods=['post'], url_path='block-results')
    def block_results(self, request, pk=None):
        inv = self.get_object()
        if not self._can_manage_results_hold(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        reason = ((request.data or {}).get('reason') or '').strip()
        inv.results_blocked = True
        inv.results_block_reason = reason or 'Fees not cleared'
        inv.results_blocked_by = request.user
        inv.results_blocked_at = timezone.now()
        inv.save(update_fields=['results_blocked', 'results_block_reason', 'results_blocked_by', 'results_blocked_at', 'updated_at'])
        ResultsHoldLog.objects.create(
            invoice=inv,
            action='held',
            reason=inv.results_block_reason,
            source='manual',
            acted_by=request.user,
            acted_at=inv.results_blocked_at or timezone.now(),
        )
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='RESULTS_BLOCKED',
            ip_address=get_client_ip(request),
            details=f'Blocked results for {inv.student.student_id} T{inv.term_number}/{inv.academic_year}.',
        )
        return Response(InvoiceSerializer(inv).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='unblock-results')
    def unblock_results(self, request, pk=None):
        inv = self.get_object()
        if not self._can_manage_results_hold(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        inv.results_blocked = False
        inv.results_block_reason = None
        inv.results_blocked_by = None
        inv.results_blocked_at = None
        inv.save(update_fields=['results_blocked', 'results_block_reason', 'results_blocked_by', 'results_blocked_at', 'updated_at'])
        ResultsHoldLog.objects.create(
            invoice=inv,
            action='released',
            reason='Manual release',
            source='manual',
            acted_by=request.user,
            acted_at=timezone.now(),
        )
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='RESULTS_UNBLOCKED',
            ip_address=get_client_ip(request),
            details=f'Unblocked results for {inv.student.student_id} T{inv.term_number}/{inv.academic_year}.',
        )
        return Response(InvoiceSerializer(inv).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='hold-results')
    def hold_results_bulk(self, request):
        """
        Bulk-hold results for defaulters in a term (optionally scoped to a class).
        Payload: { year, term, class_id?, reason? }
        """
        if not self._can_manage_results_hold(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        year = (request.data or {}).get('year')
        term = (request.data or {}).get('term')
        class_id = (request.data or {}).get('class_id')
        reason = ((request.data or {}).get('reason') or '').strip() or 'Outstanding fees'
        if not (str(year).isdigit() and str(term).isdigit()):
            return Response({'detail': 'year and term are required.'}, status=status.HTTP_400_BAD_REQUEST)
        year = int(year)
        term = int(term)
        qs = Invoice.objects.filter(academic_year=year, term_number=term, status__in=['unpaid', 'partial'])
        if str(class_id).isdigit():
            qs = qs.filter(student__current_class_id=int(class_id))
        now_ts = timezone.now()
        invoices = list(qs.select_related('student')[:5000])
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
                source='bulk',
                acted_by=request.user,
                acted_at=now_ts,
            )
            for inv in invoices
        ])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='RESULTS_BULK_HELD',
            ip_address=get_client_ip(request),
            details=f'Bulk-held results count={n} T{term}/{year} class_id={class_id or ""}.',
        )
        return Response({'held': n}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='release-results')
    def release_results_bulk(self, request):
        """
        Bulk-release held results in a term (optionally scoped to a class).
        Payload: { year, term, class_id? }
        """
        if not self._can_manage_results_hold(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        year = (request.data or {}).get('year')
        term = (request.data or {}).get('term')
        class_id = (request.data or {}).get('class_id')
        if not (str(year).isdigit() and str(term).isdigit()):
            return Response({'detail': 'year and term are required.'}, status=status.HTTP_400_BAD_REQUEST)
        year = int(year)
        term = int(term)
        qs = Invoice.objects.filter(academic_year=year, term_number=term, results_blocked=True)
        if str(class_id).isdigit():
            qs = qs.filter(student__current_class_id=int(class_id))
        invoices = list(qs[:5000])
        n = qs.update(
            results_blocked=False,
            results_block_reason=None,
            results_blocked_by=None,
            results_blocked_at=None,
        )
        ResultsHoldLog.objects.bulk_create([
            ResultsHoldLog(
                invoice=inv,
                action='released',
                reason='Bulk release',
                source='bulk',
                acted_by=request.user,
                acted_at=timezone.now(),
            )
            for inv in invoices
        ])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='RESULTS_BULK_RELEASED',
            ip_address=get_client_ip(request),
            details=f'Bulk-released results count={n} T{term}/{year} class_id={class_id or ""}.',
        )
        return Response({'released': n}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='defaulters')
    def defaulters(self, request):
        """
        Convenience endpoint: invoices that are unpaid/partial for a given term/year.
        """
        year = (request.query_params.get('year') or '').strip()
        term = (request.query_params.get('term') or '').strip()
        qs = self.get_queryset().filter(status__in=['unpaid', 'partial'])
        if year.isdigit():
            qs = qs.filter(academic_year=int(year))
        if term.isdigit():
            qs = qs.filter(term_number=int(term))
        qs = qs.order_by('status', '-amount_due', 'student__student_id')[:300]
        return Response(InvoiceSerializer(qs, many=True).data)


class InvoiceAdjustmentViewSet(viewsets.ModelViewSet):
    queryset = InvoiceAdjustment.objects.select_related('student', 'created_by').all().order_by('-academic_year', '-term_number', '-created_at')
    serializer_class = InvoiceAdjustmentSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        year = (self.request.query_params.get('year') or '').strip()
        term = (self.request.query_params.get('term') or '').strip()
        student_id = (self.request.query_params.get('student') or '').strip()
        kind = (self.request.query_params.get('kind') or '').strip()
        active = (self.request.query_params.get('active') or '').strip()

        if year.isdigit():
            qs = qs.filter(academic_year=int(year))
        if term.isdigit():
            qs = qs.filter(term_number=int(term))
        if student_id.isdigit():
            qs = qs.filter(student_id=int(student_id))
        if kind:
            qs = qs.filter(kind=kind)
        if active in ['0', '1']:
            qs = qs.filter(is_active=(active == '1'))
        return qs

    def perform_create(self, serializer):
        obj = serializer.save(created_by=self.request.user)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='INVOICE_ADJUSTMENT_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Adjustment created for student_id={obj.student_id} T{obj.term_number}/{obj.academic_year} kind={obj.kind} amount={obj.amount}.',
        )

    def perform_update(self, serializer):
        obj = serializer.save()
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='INVOICE_ADJUSTMENT_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Adjustment updated id={obj.id} student_id={obj.student_id} T{obj.term_number}/{obj.academic_year}.',
        )

    def perform_destroy(self, instance):
        sid = instance.student_id
        y = instance.academic_year
        t = instance.term_number
        iid = instance.id
        instance.delete()
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='INVOICE_ADJUSTMENT_DELETED',
            ip_address=get_client_ip(self.request),
            details=f'Adjustment deleted id={iid} student_id={sid} T{t}/{y}.',
        )


class DepositBatchViewSet(viewsets.ModelViewSet):
    queryset = DepositBatch.objects.all().order_by('-deposit_date', '-created_at')
    serializer_class = DepositBatchSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        q = (self.request.query_params.get('q') or '').strip()
        posted = (self.request.query_params.get('posted') or '').strip().lower()
        date_from = (self.request.query_params.get('date_from') or '').strip()
        date_to = (self.request.query_params.get('date_to') or '').strip()
        if posted in ('1', 'true', 'yes'):
            qs = qs.filter(is_posted=True)
        if posted in ('0', 'false', 'no'):
            qs = qs.filter(is_posted=False)
        if date_from:
            try:
                qs = qs.filter(deposit_date__gte=date.fromisoformat(date_from))
            except Exception:
                pass
        if date_to:
            try:
                qs = qs.filter(deposit_date__lte=date.fromisoformat(date_to))
            except Exception:
                pass
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(bank_name__icontains=q) | Q(reference__icontains=q))
        return qs

    def perform_create(self, serializer):
        obj = serializer.save(created_by=self.request.user)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='DEPOSIT_BATCH_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Created deposit batch id={obj.id}.',
        )

    @action(detail=True, methods=['get'], url_path='payments')
    def payments(self, request, pk=None):
        """
        List payments assigned to this deposit batch.
        """
        batch = self.get_object()
        qs = (
            Payment.objects.filter(deposit_batch=batch)
            .select_related('student', 'approved_by', 'submitted_by', 'received_by')
            .order_by('received_at', 'id')
        )[:2000]
        return Response(PaymentSerializer(qs, many=True).data)

    @action(detail=True, methods=['get'], url_path='report')
    def report(self, request, pk=None):
        """
        PDF report for reconciliation/printing.
        """
        batch = self.get_object()
        qs = (
            Payment.objects.filter(deposit_batch=batch)
            .select_related('student', 'approved_by', 'submitted_by', 'received_by')
            .order_by('received_at', 'id')
        )
        school_name = getattr(settings, "SCHOOL_NAME", None) or "Bitende Junior School"
        pdf = generate_deposit_batch_report_pdf(batch, qs, school_name=school_name)
        fname = f"deposit_batch_{batch.id}_{(batch.deposit_date.isoformat() if batch.deposit_date else 'report')}.pdf"
        return FileResponse(pdf, as_attachment=True, filename=fname, content_type='application/pdf')

    @action(detail=True, methods=['post'], url_path='add-payments')
    def add_payments(self, request, pk=None):
        batch = self.get_object()
        if batch.is_posted:
            return Response({'detail': 'Cannot modify a posted batch.'}, status=status.HTTP_400_BAD_REQUEST)
        ids = (request.data or {}).get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'ids[] is required.'}, status=status.HTTP_400_BAD_REQUEST)
        clean = []
        for x in ids:
            try:
                clean.append(int(x))
            except Exception:
                pass
        clean = list(dict.fromkeys(clean))[:500]
        if not clean:
            return Response({'detail': 'No valid ids.'}, status=status.HTTP_400_BAD_REQUEST)
        qs = Payment.objects.filter(id__in=clean, method='bank', status__in=['approved', 'received'], deposit_batch__isnull=True)
        n = qs.update(deposit_batch=batch)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='DEPOSIT_BATCH_ADD_PAYMENTS',
            ip_address=get_client_ip(request),
            details=f'Batch id={batch.id} added payments={n}.',
        )
        return Response({'added': n})

    @action(detail=True, methods=['post'], url_path='remove-payments')
    def remove_payments(self, request, pk=None):
        batch = self.get_object()
        if batch.is_posted:
            return Response({'detail': 'Cannot modify a posted batch.'}, status=status.HTTP_400_BAD_REQUEST)
        ids = (request.data or {}).get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'ids[] is required.'}, status=status.HTTP_400_BAD_REQUEST)
        clean = []
        for x in ids:
            try:
                clean.append(int(x))
            except Exception:
                pass
        clean = list(dict.fromkeys(clean))[:500]
        n = Payment.objects.filter(id__in=clean, deposit_batch=batch).update(deposit_batch=None)
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='DEPOSIT_BATCH_REMOVE_PAYMENTS',
            ip_address=get_client_ip(request),
            details=f'Batch id={batch.id} removed payments={n}.',
        )
        return Response({'removed': n})

    @action(detail=True, methods=['post'], url_path='mark-posted')
    def mark_posted(self, request, pk=None):
        batch = self.get_object()
        batch.is_posted = True
        batch.posted_at = timezone.now()
        batch.posted_by = request.user
        batch.save(update_fields=['is_posted', 'posted_at', 'posted_by', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='DEPOSIT_BATCH_POSTED',
            ip_address=get_client_ip(request),
            details=f'Posted deposit batch id={batch.id}.',
        )
        return Response(DepositBatchSerializer(batch).data)


class CashbookCloseViewSet(viewsets.ModelViewSet):
    queryset = CashbookClose.objects.select_related('cashier', 'closed_by').all().order_by('-close_date', '-created_at')
    serializer_class = CashbookCloseSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        close_date_q = (self.request.query_params.get('close_date') or '').strip()
        cashier_q = (self.request.query_params.get('cashier') or '').strip()
        status_q = (self.request.query_params.get('status') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()
        if close_date_q:
            try:
                qs = qs.filter(close_date=date.fromisoformat(close_date_q))
            except Exception:
                pass
        if cashier_q.isdigit():
            qs = qs.filter(cashier_id=int(cashier_q))
        if status_q:
            qs = qs.filter(status=status_q)
        if q:
            qs = qs.filter(Q(notes__icontains=q) | Q(cashier__username__icontains=q) | Q(closed_by__username__icontains=q))
        return qs

    @action(detail=False, methods=['get'], url_path='summary')
    def summary(self, request):
        close_date_q = (request.query_params.get('close_date') or '').strip()
        cashier_q = (request.query_params.get('cashier') or '').strip()
        opening_cash = request.query_params.get('opening_cash') or '0'
        counted_cash_on_hand = request.query_params.get('counted_cash_on_hand') or '0'
        try:
            close_date_v = date.fromisoformat(close_date_q) if close_date_q else timezone.localdate()
        except Exception:
            return Response({'detail': 'Invalid close_date.'}, status=status.HTTP_400_BAD_REQUEST)
        cashier = User.objects.filter(id=int(cashier_q)).first() if cashier_q.isdigit() else None
        return Response(_build_cashbook_snapshot(
            close_date_v,
            cashier=cashier,
            opening_cash=opening_cash,
            counted_cash_on_hand=counted_cash_on_hand,
        ))

    @action(detail=False, methods=['get'], url_path='handover')
    def handover(self, request):
        close_date_q = (request.query_params.get('close_date') or '').strip()
        cashier_q = (request.query_params.get('cashier') or '').strip()
        try:
            close_date_v = date.fromisoformat(close_date_q) if close_date_q else timezone.localdate()
        except Exception:
            return Response({'detail': 'Invalid close_date.'}, status=status.HTTP_400_BAD_REQUEST)
        cashier = User.objects.filter(id=int(cashier_q)).first() if cashier_q.isdigit() else None
        summary = _build_cashbook_handover(close_date_v, cashier=cashier)
        due, cutoff_raw = _handover_alert_is_due()
        summary['alerts'] = _handover_alert_context(summary)
        summary['handover_alert_due'] = bool(due and summary['alerts'])
        summary['handover_alert_time'] = cutoff_raw
        created = _ensure_cashbook_handover_notification(request.user, summary)
        summary['handover_alert_notified'] = bool(created)
        return Response(summary)

    def perform_create(self, serializer):
        close_date_v = serializer.validated_data.get('close_date') or timezone.localdate()
        cashier = serializer.validated_data.get('cashier')
        opening_cash = serializer.validated_data.get('opening_cash') or Decimal('0.00')
        counted_cash_on_hand = serializer.validated_data.get('counted_cash_on_hand') or Decimal('0.00')
        snapshot = _build_cashbook_snapshot(
            close_date_v,
            cashier=cashier,
            opening_cash=opening_cash,
            counted_cash_on_hand=counted_cash_on_hand,
        )
        obj = serializer.save(
            status='closed',
            cash_received_total=_to_decimal(snapshot.get('cash_received_total')),
            non_cash_received_total=_to_decimal(snapshot.get('non_cash_received_total')),
            approved_expense_total=_to_decimal(snapshot.get('approved_expense_total')),
            expected_cash_on_hand=_to_decimal(snapshot.get('expected_cash_on_hand')),
            variance_amount=_to_decimal(snapshot.get('variance_amount')),
            deposit_batch_total=_to_decimal(snapshot.get('deposit_batch_total')),
            payment_count=int(snapshot.get('payment_count') or 0),
            expense_count=int(snapshot.get('expense_count') or 0),
            snapshot=snapshot,
            closed_by=self.request.user,
            closed_at=timezone.now(),
        )
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='CASHBOOK_CLOSED',
            ip_address=get_client_ip(self.request),
            details=f'Closed cashbook id={obj.id} date={obj.close_date} cashier_id={obj.cashier_id or ""}.',
        )

    @action(detail=True, methods=['get'], url_path='report')
    def report(self, request, pk=None):
        obj = self.get_object()
        school_name = getattr(settings, "SCHOOL_NAME", None) or "Bitende Junior School"
        pdf = generate_cashbook_close_pdf(obj, school_name=school_name)
        fname = f"cashbook_{obj.id}_{obj.close_date.isoformat()}.pdf"
        return FileResponse(pdf, as_attachment=True, filename=fname, content_type='application/pdf')

    @action(detail=False, methods=['get'], url_path='handover-report')
    def handover_report(self, request):
        close_date_q = (request.query_params.get('close_date') or '').strip()
        cashier_q = (request.query_params.get('cashier') or '').strip()
        try:
            close_date_v = date.fromisoformat(close_date_q) if close_date_q else timezone.localdate()
        except Exception:
            return Response({'detail': 'Invalid close_date.'}, status=status.HTTP_400_BAD_REQUEST)
        cashier = User.objects.filter(id=int(cashier_q)).first() if cashier_q.isdigit() else None
        summary = _build_cashbook_handover(close_date_v, cashier=cashier)
        school_name = getattr(settings, "SCHOOL_NAME", None) or "Bitende Junior School"
        pdf = generate_cashier_handover_pdf(summary, school_name=school_name)
        scope = getattr(cashier, 'username', None) or 'school'
        fname = f"cashier_handover_{scope}_{close_date_v.isoformat()}.pdf"
        return FileResponse(pdf, as_attachment=True, filename=fname, content_type='application/pdf')


class InstallmentPlanViewSet(viewsets.ModelViewSet):
    queryset = InstallmentPlan.objects.select_related('student', 'invoice', 'created_by', 'approved_by').prefetch_related('items').all().order_by('-created_at')
    serializer_class = InstallmentPlanSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        student_q = (self.request.query_params.get('student') or '').strip()
        year_q = (self.request.query_params.get('year') or '').strip()
        term_q = (self.request.query_params.get('term') or '').strip()
        status_q = (self.request.query_params.get('status') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()
        if student_q.isdigit():
            qs = qs.filter(student_id=int(student_q))
        if year_q.isdigit():
            qs = qs.filter(academic_year=int(year_q))
        if term_q.isdigit():
            qs = qs.filter(term_number=int(term_q))
        if status_q:
            qs = qs.filter(status=status_q)
        if q:
            qs = qs.filter(
                Q(student__student_id__icontains=q)
                | Q(student__first_name__icontains=q)
                | Q(student__last_name__icontains=q)
                | Q(title__icontains=q)
                | Q(notes__icontains=q)
            )
        return qs

    def perform_create(self, serializer):
        student = serializer.validated_data.get('student')
        year_v = serializer.validated_data.get('academic_year')
        term_v = serializer.validated_data.get('term_number')
        invoice = Invoice.objects.filter(student=student, academic_year=year_v, term_number=term_v).first()
        role = get_role(self.request.user)
        obj = serializer.save(
            created_by=self.request.user,
            approved_by=self.request.user if (self.request.user.is_superuser or role in ['superadmin', 'bursar']) else None,
            invoice=invoice,
        )
        _refresh_finance_commitments(student, year_v, term_v)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='INSTALLMENT_PLAN_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Installment plan id={obj.id} student_id={obj.student_id} T{obj.term_number}/{obj.academic_year}.',
        )

    def perform_update(self, serializer):
        obj = serializer.save(
            invoice=Invoice.objects.filter(
                student=serializer.instance.student,
                academic_year=serializer.instance.academic_year,
                term_number=serializer.instance.term_number,
            ).first()
        )
        _refresh_finance_commitments(obj.student, obj.academic_year, obj.term_number)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='INSTALLMENT_PLAN_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Installment plan id={obj.id} updated.',
        )

    @action(detail=True, methods=['post'], url_path='send-reminder')
    def send_reminder(self, request, pk=None):
        plan = self.get_object()
        _refresh_finance_commitments(plan.student, plan.academic_year, plan.term_number)
        next_item = plan.items.exclude(status__in=['paid', 'cancelled']).order_by('due_date', 'id').first()
        if not next_item:
            return Response({'detail': 'No pending installment remains on this plan.'}, status=status.HTTP_400_BAD_REQUEST)
        contacts = _get_parent_contacts(plan.student)
        channel = ((request.data or {}).get('channel') or 'sms').strip().lower()
        if channel not in ['sms', 'email', 'both']:
            channel = 'sms'
        msg = (
            f"Bitende Junior School: installment reminder for {plan.student.first_name} {plan.student.last_name} "
            f"({plan.student.student_id}). {next_item.label or 'Installment'} of UGX {next_item.amount} is due on "
            f"{next_item.due_date}. Plan: {plan.title}."
        )
        email_count = 0
        sms_count = 0
        if channel in ['sms', 'both']:
            for phone in contacts['phones']:
                sms_ok = send_sms(phone, msg)
                _record_fee_reminder_log(
                    student=plan.student,
                    created_by=request.user,
                    channel='sms',
                    status_v='sent' if sms_ok else 'failed',
                    recipient=phone,
                    message=msg,
                    invoice=plan.invoice,
                    plan=plan,
                    installment=next_item,
                    provider='system_sms',
                )
                if sms_ok:
                    sms_count += 1
        if channel in ['email', 'both'] and contacts['emails']:
            ok = send_email(
                'Installment Reminder',
                contacts['emails'],
                'school/emails/fee_reminder_email.html',
                {
                    'student': plan.student,
                    'title': plan.title,
                    'amount': next_item.amount,
                    'due_date': next_item.due_date,
                    'term_number': plan.term_number,
                    'academic_year': plan.academic_year,
                    'message_text': msg,
                },
            )
            for email in contacts['emails']:
                _record_fee_reminder_log(
                    student=plan.student,
                    created_by=request.user,
                    channel='email',
                    status_v='sent' if ok else 'failed',
                    recipient=email,
                    message=msg,
                    invoice=plan.invoice,
                    plan=plan,
                    installment=next_item,
                    provider='smtp',
                )
                if ok:
                    email_count += 1
        if not sms_count and not email_count:
            return Response({'detail': 'No parent contacts found for this student.'}, status=status.HTTP_400_BAD_REQUEST)
        next_item.reminder_count = int(next_item.reminder_count or 0) + 1
        next_item.last_reminder_at = timezone.now()
        next_item.save(update_fields=['reminder_count', 'last_reminder_at', 'updated_at'])
        return Response({'detail': 'Reminder sent.', 'sms_count': sms_count, 'email_count': email_count})


class FeePromiseViewSet(viewsets.ModelViewSet):
    queryset = FeePromise.objects.select_related('student', 'installment', 'installment__plan', 'created_by').all().order_by('-created_at')
    serializer_class = FeePromiseSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        student_q = (self.request.query_params.get('student') or '').strip()
        year_q = (self.request.query_params.get('year') or '').strip()
        term_q = (self.request.query_params.get('term') or '').strip()
        status_q = (self.request.query_params.get('status') or '').strip()
        overdue_q = (self.request.query_params.get('overdue') or '').strip().lower()
        if student_q.isdigit():
            qs = qs.filter(student_id=int(student_q))
        if year_q.isdigit():
            qs = qs.filter(academic_year=int(year_q))
        if term_q.isdigit():
            qs = qs.filter(term_number=int(term_q))
        if status_q:
            qs = qs.filter(status=status_q)
        if overdue_q in ['1', 'true', 'yes']:
            qs = qs.filter(status='open', promised_for__lt=timezone.localdate())
        return qs

    def perform_create(self, serializer):
        installment = serializer.validated_data.get('installment')
        extra = {}
        if installment and not serializer.validated_data.get('student'):
            extra['student'] = installment.plan.student
            extra['academic_year'] = installment.plan.academic_year
            extra['term_number'] = installment.plan.term_number
        obj = serializer.save(created_by=self.request.user, **extra)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='FEE_PROMISE_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Fee promise id={obj.id} student_id={obj.student_id} amount={obj.amount}.',
        )
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Fee promise recorded',
                message=f"{obj.student.student_id} promised UGX {obj.amount} by {obj.promised_for}.",
                link_page='fee_promises',
                link_object_id=obj.id,
                student=obj.student,
                school_class=getattr(obj.student, 'current_class', None),
                meta={'promise_id': obj.id, 'amount': str(obj.amount), 'promised_for': obj.promised_for.isoformat() if obj.promised_for else None},
            )
        except Exception:
            pass

    def perform_update(self, serializer):
        obj = serializer.save()
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='FEE_PROMISE_UPDATED',
            ip_address=get_client_ip(self.request),
            details=f'Fee promise id={obj.id} updated.',
        )
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Fee promise updated',
                message=f"{obj.student.student_id} promise is now {obj.status}.",
                link_page='fee_promises',
                link_object_id=obj.id,
                student=obj.student,
                school_class=getattr(obj.student, 'current_class', None),
                meta={'promise_id': obj.id, 'status': obj.status},
            )
        except Exception:
            pass

    @action(detail=True, methods=['post'], url_path='send-reminder')
    def send_reminder(self, request, pk=None):
        promise = self.get_object()
        contacts = _get_parent_contacts(promise.student)
        msg = (
            f"Bitende Junior School: reminder for fee promise on {promise.student.first_name} {promise.student.last_name} "
            f"({promise.student.student_id}). Promised amount UGX {promise.amount} was due by {promise.promised_for}."
        )
        sms_count = 0
        email_count = 0
        for phone in contacts['phones']:
            sms_ok = send_sms(phone, msg)
            _record_fee_reminder_log(
                student=promise.student,
                created_by=request.user,
                channel='sms',
                status_v='sent' if sms_ok else 'failed',
                recipient=phone,
                message=msg,
                promise=promise,
                provider='system_sms',
            )
            if sms_ok:
                sms_count += 1
        if contacts['emails']:
            ok = send_email(
                'Fee Promise Reminder',
                contacts['emails'],
                'school/emails/fee_reminder_email.html',
                {
                    'student': promise.student,
                    'title': 'Fee promise reminder',
                    'amount': promise.amount,
                    'due_date': promise.promised_for,
                    'term_number': promise.term_number,
                    'academic_year': promise.academic_year,
                    'message_text': msg,
                },
            )
            for email in contacts['emails']:
                _record_fee_reminder_log(
                    student=promise.student,
                    created_by=request.user,
                    channel='email',
                    status_v='sent' if ok else 'failed',
                    recipient=email,
                    message=msg,
                    promise=promise,
                    provider='smtp',
                )
                if ok:
                    email_count += 1
        if not sms_count and not email_count:
            return Response({'detail': 'No parent contacts found for this student.'}, status=status.HTTP_400_BAD_REQUEST)
        promise.reminder_count = int(promise.reminder_count or 0) + 1
        promise.last_reminder_at = timezone.now()
        promise.save(update_fields=['reminder_count', 'last_reminder_at', 'updated_at'])
        return Response({'detail': 'Reminder sent.', 'sms_count': sms_count, 'email_count': email_count})

    @action(detail=True, methods=['post'], url_path='mark-kept')
    def mark_kept(self, request, pk=None):
        promise = self.get_object()
        promise.status = 'kept'
        promise.fulfilled_at = timezone.now()
        promise.save(update_fields=['status', 'fulfilled_at', 'updated_at'])
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Fee promise kept',
                message=f"{promise.student.student_id} fulfilled a fee promise of UGX {promise.amount}.",
                link_page='fee_promises',
                link_object_id=promise.id,
                student=promise.student,
                school_class=getattr(promise.student, 'current_class', None),
                meta={'promise_id': promise.id, 'status': 'kept'},
            )
        except Exception:
            pass
        return Response(FeePromiseSerializer(promise).data)

    @action(detail=True, methods=['post'], url_path='mark-missed')
    def mark_missed(self, request, pk=None):
        promise = self.get_object()
        promise.status = 'missed'
        promise.fulfilled_at = None
        promise.save(update_fields=['status', 'fulfilled_at', 'updated_at'])
        try:
            notify_roles(
                ['bursar', 'superadmin'] + ADMIN_ROLE_LIST,
                category='finance',
                title='Fee promise missed',
                message=f"{promise.student.student_id} missed a promise due on {promise.promised_for}.",
                link_page='fee_promises',
                link_object_id=promise.id,
                student=promise.student,
                school_class=getattr(promise.student, 'current_class', None),
                meta={'promise_id': promise.id, 'status': 'missed', 'promised_for': promise.promised_for.isoformat() if promise.promised_for else None},
            )
        except Exception:
            pass
        return Response(FeePromiseSerializer(promise).data)


class FeeReminderLogViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = FeeReminderLog.objects.select_related('student', 'invoice', 'plan', 'installment', 'promise', 'created_by').all().order_by('-created_at')
    serializer_class = FeeReminderLogSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        student_q = (self.request.query_params.get('student') or '').strip()
        year_q = (self.request.query_params.get('year') or '').strip()
        term_q = (self.request.query_params.get('term') or '').strip()
        channel_q = (self.request.query_params.get('channel') or '').strip()
        status_q = (self.request.query_params.get('status') or '').strip()
        if student_q.isdigit():
            qs = qs.filter(student_id=int(student_q))
        if year_q.isdigit():
            qs = qs.filter(academic_year=int(year_q))
        if term_q.isdigit():
            qs = qs.filter(term_number=int(term_q))
        if channel_q:
            qs = qs.filter(channel=channel_q)
        if status_q:
            qs = qs.filter(status=status_q)
        return qs


class ExpenseCategoryViewSet(viewsets.ModelViewSet):
    queryset = ExpenseCategory.objects.all().order_by('name')
    serializer_class = ExpenseCategorySerializer
    permission_classes = [IsFinanceUser]

    def destroy(self, request, *args, **kwargs):
        if not IsSuperUser().has_permission(request, self):
            return Response({'detail': 'Only super admin can delete categories.'}, status=status.HTTP_403_FORBIDDEN)
        return super().destroy(request, *args, **kwargs)


class ExpenseViewSet(viewsets.ModelViewSet):
    queryset = Expense.objects.select_related('category', 'created_by', 'approved_by').all().order_by('-expense_date', '-created_at')
    serializer_class = ExpenseSerializer
    permission_classes = [IsFinanceUser]

    def get_queryset(self):
        qs = super().get_queryset()
        status_v = (self.request.query_params.get('status') or '').strip()
        cat = (self.request.query_params.get('category') or '').strip()
        month = (self.request.query_params.get('month') or '').strip()
        year = (self.request.query_params.get('year') or '').strip()
        q = (self.request.query_params.get('q') or '').strip()
        if status_v:
            qs = qs.filter(status=status_v)
        if cat.isdigit():
            qs = qs.filter(category_id=int(cat))
        if month.isdigit() and year.isdigit():
            qs = qs.filter(expense_date__year=int(year), expense_date__month=int(month))
        if q:
            qs = qs.filter(Q(vendor__icontains=q) | Q(description__icontains=q))
        return qs

    def perform_create(self, serializer):
        obj = serializer.save(created_by=self.request.user)
        SecurityAuditLog.objects.create(
            user=self.request.user,
            event_type='EXPENSE_CREATED',
            ip_address=get_client_ip(self.request),
            details=f'Created expense id={obj.id} amount={obj.amount}.',
        )

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, pk=None):
        e = self.get_object()
        if e.status != 'pending':
            return Response({'detail': 'Only pending expenses can be approved.'}, status=status.HTTP_400_BAD_REQUEST)
        e.status = 'approved'
        e.approved_by = request.user
        e.approved_at = timezone.now()
        notes = ((request.data or {}).get('review_notes') or '').strip()
        if notes:
            e.review_notes = notes
        e.save(update_fields=['status', 'approved_by', 'approved_at', 'review_notes', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='EXPENSE_APPROVED',
            ip_address=get_client_ip(request),
            details=f'Approved expense id={e.id}.',
        )
        return Response(ExpenseSerializer(e).data)

    @action(detail=True, methods=['post'], url_path='reject')
    def reject(self, request, pk=None):
        e = self.get_object()
        if e.status != 'pending':
            return Response({'detail': 'Only pending expenses can be rejected.'}, status=status.HTTP_400_BAD_REQUEST)
        e.status = 'rejected'
        notes = ((request.data or {}).get('review_notes') or '').strip()
        if notes:
            e.review_notes = notes
        e.save(update_fields=['status', 'review_notes', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='EXPENSE_REJECTED',
            ip_address=get_client_ip(request),
            details=f'Rejected expense id={e.id}.',
        )
        return Response(ExpenseSerializer(e).data)


class TermInstallmentPlanViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = TermInstallmentPlan.objects.all()
    serializer_class = TermInstallmentPlanSerializer
    permission_classes = [permissions.IsAuthenticated, IsFinanceUser]
    simple_filters = ['academic_term', 'number_of_installments']
    ordering_fields = ['created_at']
    ordering = ['-created_at']

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class StudentDebtRecordViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = StudentDebtRecord.objects.all()
    serializer_class = StudentDebtRecordSerializer
    permission_classes = [permissions.IsAuthenticated, IsFinanceUser]
    simple_filters = ['student', 'academic_term', 'is_settled']
    search_fields = ['student__first_name', 'student__last_name']
    ordering_fields = ['created_at', 'outstanding_amount']
    ordering = ['-created_at']

    @action(detail=True, methods=['post'], url_path='settle')
    def settle_debt(self, request, pk=None):
        debt = self.get_object()
        if debt.is_settled:
            return Response({'detail': 'This debt is already settled.'}, status=status.HTTP_400_BAD_REQUEST)
        
        debt.is_settled = True
        debt.settled_date = timezone.now()
        debt.settled_by = request.user
        debt.outstanding_amount = Decimal('0')
        debt.save()
        
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='STUDENT_DEBT_SETTLED',
            ip_address=get_client_ip(request),
            details=f'Debt settled for student {debt.student} from {debt.academic_term}.'
        )
        return Response(StudentDebtRecordSerializer(debt).data)


class TeacherSalaryViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = TeacherSalary.objects.all()
    serializer_class = TeacherSalarySerializer
    permission_classes = [permissions.IsAuthenticated, IsPayrollUser]
    simple_filters = ['teacher', 'academic_term', 'payment_status']
    search_fields = ['teacher__user__first_name', 'teacher__user__last_name']
    ordering_fields = ['created_at', 'base_salary', 'payment_status']
    ordering = ['-created_at']

    @action(detail=True, methods=['post'], url_path='approve')
    def approve_salary(self, request, pk=None):
        salary = self.get_object()
        if salary.payment_status != 'pending':
            return Response({'detail': 'Only pending salaries can be approved.'}, status=status.HTTP_400_BAD_REQUEST)
        
        salary.payment_status = 'approved'
        salary.approved_by = request.user
        salary.save()
        
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TEACHER_SALARY_APPROVED',
            ip_address=get_client_ip(request),
            details=f'Salary approved for teacher {salary.teacher}.'
        )
        return Response(TeacherSalarySerializer(salary).data)

    @action(detail=True, methods=['post'], url_path='mark-paid')
    def mark_paid(self, request, pk=None):
        salary = self.get_object()
        if salary.payment_status == 'paid':
            return Response({'detail': 'Salary already marked as paid.'}, status=status.HTTP_400_BAD_REQUEST)
        
        salary.payment_status = 'paid'
        salary.paid_by = request.user
        salary.paid_date = timezone.now()
        salary.amount_paid = salary.base_salary
        salary.save()
        
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='TEACHER_SALARY_PAID',
            ip_address=get_client_ip(request),
            details=f'Salary paid for teacher {salary.teacher}.'
        )
        return Response(TeacherSalarySerializer(salary).data)


class TeacherAllowanceViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = TeacherAllowance.objects.all()
    serializer_class = TeacherAllowanceSerializer
    permission_classes = [permissions.IsAuthenticated, IsPayrollUser]
    simple_filters = ['teacher', 'academic_term', 'allowance_type', 'is_paid']
    search_fields = ['teacher__user__first_name', 'teacher__user__last_name']
    ordering_fields = ['created_at', 'amount', 'allowance_type']
    ordering = ['-created_at']

    @action(detail=True, methods=['post'], url_path='mark-paid')
    def mark_paid(self, request, pk=None):
        allowance = self.get_object()
        if allowance.is_paid:
            return Response({'detail': 'Allowance already marked as paid.'}, status=status.HTTP_400_BAD_REQUEST)
        
        allowance.is_paid = True
        allowance.paid_date = timezone.now()
        allowance.save()
        
        return Response(TeacherAllowanceSerializer(allowance).data)


class StaffPayrollViewSet(SimpleFilterMixin, viewsets.ModelViewSet):
    queryset = StaffPayroll.objects.all()
    serializer_class = StaffPayrollSerializer
    permission_classes = [permissions.IsAuthenticated, IsPayrollUser]
    simple_filters = ['academic_term', 'payment_status', 'payment_method']
    search_fields = ['teacher__user__first_name', 'teacher__user__last_name', 'other_staff__first_name', 'other_staff__last_name']
    ordering_fields = ['created_at', 'net_amount', 'payment_status']
    ordering = ['-created_at']

    def _can_manage_payroll(self, user):
        role = get_role(user)
        return bool(user and user.is_authenticated and (user.is_superuser or role in ['superadmin', 'director', 'headteacher', 'bursar']))

    def _notify_payroll_paid(self, payroll):
        teacher = getattr(payroll, 'teacher', None)
        teacher_user = getattr(teacher, 'user', None) if teacher else None
        if teacher_user:
            Notification.objects.create(
                user=teacher_user,
                category='finance',
                title='Salary payment processed',
                message=f'Your payroll for {getattr(payroll.academic_term, "__str__", lambda: "the selected term")()} has been marked as paid.',
                link_page='my_pay',
                link_object_id=payroll.id,
                meta={'payroll_id': payroll.id, 'payment_status': payroll.payment_status},
            )

    def _term_dashboard(self, academic_term):
        payments_qs = Payment.objects.filter(
            academic_year=academic_term.academic_year,
            term_number=academic_term.term_number,
            status__in=['approved', 'received'],
        )
        expenses_qs = Expense.objects.filter(
            status='approved',
            expense_date__range=(academic_term.start_date, academic_term.end_date),
        )
        payroll_qs = StaffPayroll.objects.filter(academic_term=academic_term)
        salary_qs = TeacherSalary.objects.filter(academic_term=academic_term)
        allowance_qs = TeacherAllowance.objects.filter(academic_term=academic_term)
        debt_qs = StudentDebtRecord.objects.filter(is_settled=False)

        collected_total = _to_decimal(payments_qs.aggregate(total=Sum('amount'))['total'])
        approved_expense_total = _to_decimal(expenses_qs.aggregate(total=Sum('amount'))['total'])
        paid_payroll_total = _to_decimal(payroll_qs.filter(payment_status='paid').aggregate(total=Sum('net_amount'))['total'])
        approved_payroll_total = _to_decimal(payroll_qs.filter(payment_status='approved').aggregate(total=Sum('net_amount'))['total'])
        pending_payroll_total = _to_decimal(payroll_qs.filter(payment_status='pending').aggregate(total=Sum('net_amount'))['total'])
        unpaid_teacher_salary_total = _to_decimal(salary_qs.exclude(payment_status='paid').aggregate(total=Sum('base_salary'))['total'])
        unpaid_allowance_total = _to_decimal(allowance_qs.filter(is_paid=False).aggregate(total=Sum('amount'))['total'])
        old_debt_total = _to_decimal(
            debt_qs.exclude(academic_term=academic_term).aggregate(total=Sum('outstanding_amount'))['total']
        )
        current_term_debt_total = _to_decimal(
            debt_qs.filter(academic_term=academic_term).aggregate(total=Sum('outstanding_amount'))['total']
        )

        class_rows = []
        active_students = Student.objects.select_related('current_class').filter(status='active')
        grouped = {}
        for stu in active_students:
            class_id = getattr(stu, 'current_class_id', None)
            if not class_id:
                continue
            class_name = getattr(getattr(stu, 'current_class', None), 'level', None) or 'Unassigned'
            row = grouped.setdefault(class_id, {
                'class_id': class_id,
                'class_name': class_name,
                'students': 0,
                'expected_fees': Decimal('0.00'),
                'collected_fees': Decimal('0.00'),
                'outstanding_fees': Decimal('0.00'),
            })
            row['students'] += 1
            opening = _opening_balance_before_term(stu, academic_term.academic_year, academic_term.term_number)
            adj_now = _adjustments_for_term(stu, academic_term.academic_year, academic_term.term_number)
            term_due = (_base_due_for_term(stu, academic_term.academic_year, academic_term.term_number) + _class_extras_for_term(stu, academic_term.academic_year, academic_term.term_number) + adj_now).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_now = _payments_for_term(stu, academic_term.academic_year, academic_term.term_number)
            credit_bf = opening if opening > 0 else Decimal('0.00')
            arrears_bf = (-opening) if opening < 0 else Decimal('0.00')
            total_to_settle = (term_due + arrears_bf).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            available = (credit_bf + paid_now).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            paid_applied = min(available, total_to_settle)
            balance_due = (total_to_settle - paid_applied).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            row['expected_fees'] += total_to_settle
            row['collected_fees'] += paid_applied
            row['outstanding_fees'] += balance_due

        for row in sorted(grouped.values(), key=lambda item: item['class_name']):
            class_rows.append({
                'class_id': row['class_id'],
                'class_name': row['class_name'],
                'students': row['students'],
                'expected_fees': str(row['expected_fees'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'collected_fees': str(row['collected_fees'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'outstanding_fees': str(row['outstanding_fees'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            })

        expense_rows = list(
            expenses_qs.values('category__name')
            .annotate(total=Sum('amount'), count=Count('id'))
            .order_by('-total')
        )
        expense_breakdown = [
            {
                'category': item.get('category__name') or 'Uncategorised',
                'count': int(item.get('count') or 0),
                'total_amount': str(_to_decimal(item.get('total')).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            }
            for item in expense_rows
        ]

        recent_payroll = StaffPayrollSerializer(payroll_qs.select_related('teacher__user', 'other_staff', 'academic_term')[:12], many=True).data
        return {
            'term': {
                'id': academic_term.id,
                'academic_year': academic_term.academic_year,
                'term_number': academic_term.term_number,
                'start_date': academic_term.start_date,
                'end_date': academic_term.end_date,
            },
            'totals': {
                'collected_revenue': str(collected_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'approved_expenses': str(approved_expense_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'paid_payroll': str(paid_payroll_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'approved_payroll': str(approved_payroll_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'pending_payroll': str(pending_payroll_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'unpaid_teacher_salaries': str(unpaid_teacher_salary_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'unpaid_allowances': str(unpaid_allowance_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'current_term_debt': str(current_term_debt_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'old_term_debt': str(old_debt_total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'profit_after_expenses': str((collected_total - approved_expense_total).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
                'profit_after_paid_payroll': str((collected_total - approved_expense_total - paid_payroll_total).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)),
            },
            'counts': {
                'pending_salary_records': int(salary_qs.filter(payment_status='pending').count()),
                'approved_salary_records': int(salary_qs.filter(payment_status='approved').count()),
                'pending_payroll_records': int(payroll_qs.filter(payment_status='pending').count()),
                'approved_payroll_records': int(payroll_qs.filter(payment_status='approved').count()),
                'paid_payroll_records': int(payroll_qs.filter(payment_status='paid').count()),
                'other_staff_count': int(OtherStaff.objects.filter(is_active=True).count()),
            },
            'class_breakdown': class_rows,
            'expense_breakdown': expense_breakdown,
            'recent_payroll': recent_payroll,
        }

    @action(detail=False, methods=['get'], url_path='dashboard')
    def dashboard(self, request):
        if not self._can_manage_payroll(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        year_q = (request.query_params.get('year') or '').strip()
        term_q = (request.query_params.get('term') or '').strip()
        if year_q.isdigit() and term_q.isdigit():
            academic_term = AcademicTerm.objects.filter(academic_year=int(year_q), term_number=int(term_q)).first()
        else:
            academic_term = _current_term()
        if not academic_term:
            return Response({'detail': 'No academic term found.'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self._term_dashboard(academic_term))

    @action(detail=False, methods=['post'], url_path='generate-term')
    def generate_term_payroll(self, request):
        if not self._can_manage_payroll(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        term_id = (request.data or {}).get('academic_term')
        academic_term = AcademicTerm.objects.filter(id=term_id).first() if str(term_id or '').isdigit() else _current_term()
        if not academic_term:
            return Response({'detail': 'Academic term not found.'}, status=status.HTTP_400_BAD_REQUEST)

        created = 0
        updated = 0
        skipped = 0
        with transaction.atomic():
            for salary in TeacherSalary.objects.select_related('teacher__user').filter(academic_term=academic_term).exclude(payment_status='paid'):
                allowance_total = _to_decimal(
                    TeacherAllowance.objects.filter(teacher=salary.teacher, academic_term=academic_term, is_paid=False).aggregate(total=Sum('amount'))['total']
                )
                gross_amount = (_to_decimal(salary.base_salary) + allowance_total).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                active_qs = StaffPayroll.objects.filter(academic_term=academic_term, teacher=salary.teacher).exclude(payment_status='paid').order_by('-created_at')
                payroll = active_qs.first()
                if payroll is None:
                    StaffPayroll.objects.create(
                        academic_term=academic_term,
                        teacher=salary.teacher,
                        gross_amount=gross_amount,
                        deductions=Decimal('0.00'),
                        net_amount=gross_amount,
                        payment_method='cash',
                        payment_status='pending',
                        notes=f'Generated from salary and unpaid allowances for {academic_term}.',
                    )
                    created += 1
                else:
                    payroll.gross_amount = gross_amount
                    payroll.net_amount = (gross_amount - _to_decimal(payroll.deductions)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    payroll.notes = f'Updated from salary and unpaid allowances for {academic_term}.'
                    payroll.save(update_fields=['gross_amount', 'net_amount', 'notes', 'updated_at'])
                    updated += 1

            for staff in OtherStaff.objects.filter(is_active=True):
                active_qs = StaffPayroll.objects.filter(academic_term=academic_term, other_staff=staff).exclude(payment_status='paid').order_by('-created_at')
                payroll = active_qs.first()
                if payroll is None:
                    amount = _to_decimal(staff.base_salary)
                    StaffPayroll.objects.create(
                        academic_term=academic_term,
                        other_staff=staff,
                        gross_amount=amount,
                        deductions=Decimal('0.00'),
                        net_amount=amount,
                        payment_method='cash',
                        payment_status='pending',
                        notes=f'Generated from staff base salary for {academic_term}.',
                    )
                    created += 1
                else:
                    skipped += 1

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYROLL_GENERATED',
            ip_address=get_client_ip(request),
            details=f'Generated payroll for term id={academic_term.id}: created={created}, updated={updated}, skipped={skipped}.',
        )
        return Response({
            'detail': 'Payroll generated successfully.',
            'academic_term': academic_term.id,
            'created': created,
            'updated': updated,
            'skipped': skipped,
        }, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='my-summary', permission_classes=[permissions.IsAuthenticated])
    def my_summary(self, request):
        role = get_role(request.user)
        if role != 'teacher':
            return Response({'detail': 'Only teachers can view this summary.'}, status=status.HTTP_403_FORBIDDEN)
        teacher = Teacher.objects.filter(user=request.user).first()
        if not teacher:
            return Response({'detail': 'Teacher profile not found.'}, status=status.HTTP_404_NOT_FOUND)
        salaries = TeacherSalary.objects.filter(teacher=teacher).select_related('academic_term').order_by('-created_at')
        allowances = TeacherAllowance.objects.filter(teacher=teacher).select_related('academic_term').order_by('-created_at')
        payroll = StaffPayroll.objects.filter(teacher=teacher).select_related('academic_term').order_by('-created_at')
        latest_salary = salaries.first()
        latest_payroll = payroll.first()
        return Response({
            'teacher_name': request.user.get_full_name() or request.user.username,
            'latest_salary': TeacherSalarySerializer(latest_salary).data if latest_salary else None,
            'latest_payroll': StaffPayrollSerializer(latest_payroll).data if latest_payroll else None,
            'salary_history': TeacherSalarySerializer(salaries[:12], many=True).data,
            'allowance_history': TeacherAllowanceSerializer(allowances[:12], many=True).data,
            'payroll_history': StaffPayrollSerializer(payroll[:12], many=True).data,
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='approve')
    def approve_payroll(self, request, pk=None):
        if not self._can_manage_payroll(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        payroll = self.get_object()
        if payroll.payment_status != 'pending':
            return Response({'detail': 'Only pending payroll can be approved.'}, status=status.HTTP_400_BAD_REQUEST)
        
        payroll.payment_status = 'approved'
        payroll.approved_by = request.user
        payroll.save(update_fields=['payment_status', 'approved_by', 'updated_at'])
        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYROLL_APPROVED',
            ip_address=get_client_ip(request),
            details=f'Payroll approved id={payroll.id}.',
        )
        return Response(StaffPayrollSerializer(payroll).data)

    @action(detail=True, methods=['post'], url_path='mark-paid')
    def mark_paid(self, request, pk=None):
        if not self._can_manage_payroll(request.user):
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)
        payroll = self.get_object()
        if payroll.payment_status == 'paid':
            return Response({'detail': 'Payroll already marked as paid.'}, status=status.HTTP_400_BAD_REQUEST)
        
        payroll.payment_status = 'paid'
        payroll.paid_by = request.user
        payroll.paid_date = timezone.now()
        payroll.save(update_fields=['payment_status', 'paid_by', 'paid_date', 'updated_at'])

        if payroll.teacher:
            salary = TeacherSalary.objects.filter(teacher=payroll.teacher, academic_term=payroll.academic_term).exclude(payment_status='paid').order_by('-created_at').first()
            if salary:
                salary.payment_status = 'paid'
                salary.paid_by = request.user
                salary.paid_date = payroll.paid_date
                salary.amount_paid = _to_decimal(salary.base_salary)
                salary.save(update_fields=['payment_status', 'paid_by', 'paid_date', 'amount_paid', 'updated_at'])
            TeacherAllowance.objects.filter(
                teacher=payroll.teacher,
                academic_term=payroll.academic_term,
                is_paid=False,
            ).update(is_paid=True, paid_date=payroll.paid_date)

        SecurityAuditLog.objects.create(
            user=request.user,
            event_type='PAYROLL_PAID',
            ip_address=get_client_ip(request),
            details=f'Payroll paid id={payroll.id}.',
        )
        self._notify_payroll_paid(payroll)
        return Response(StaffPayrollSerializer(payroll).data)

