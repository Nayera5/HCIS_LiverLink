"""
Billing & Payments API (spec §13). Permissions follow the same pattern as apps.registry.views:

    billing.manage_services   service catalog CRUD      super_admin, billing_admin
    billing.view              invoices/payments (read)  super_admin, billing_admin
    billing.create_invoice    create/cancel invoices     super_admin, billing_admin
    billing.record_payment    record a desk payment      super_admin, billing_admin
    self.invoices             own invoices (portal)       patients (incl. donors)
                              + pay own invoice online (Paymob)

Paymob callbacks (/api/payments/paymob/...) need no login: they are trusted only when their HMAC
signature checks out (apps.billing.paymob).

No audit log entries are written for billing yet: AuditLog.patient is the only domain link it
supports today, and billing's own records (Invoice/Payment) are themselves the record of who
issued an invoice or received a payment via `issued_by` / `received_by`.
"""
from io import BytesIO

from django.db.models import Q
from django.conf import settings
from django.http import FileResponse, Http404, HttpResponseRedirect
from django.urls import reverse
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import HasCapability
from apps.accounts.rbac import get_staff_profile
from apps.registry.models import Patient

from . import paymob
from .models import Invoice, Payment, Service
from .serializers import (
    InvoiceCreateSerializer, InvoiceDetailSerializer, InvoiceListSerializer, PaymentCreateSerializer,
    PaymentSerializer, ServiceSerializer,
)


class BillingPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class ServicePagination(BillingPagination):
    """
    Catalog pages. The invoice form still asks for up to max_page_size active services in one
    request so it can offer them all in its picker.
    """

    page_size = 10


# --------------------------------------------------------------------------- service catalog

class ServiceListCreateView(generics.ListCreateAPIView):
    """
    GET  /api/services/?category=&coding_system=&status=&active_only=&page=&page_size=
         (billing.view, or services.view: the read-only Services page for clinical staff & patients)
    POST /api/services/                                                                (billing.manage_services)

    Paginated: {count, next, previous, results}; 10 per page by default, page_size up to 100.
    """

    serializer_class = ServiceSerializer
    pagination_class = ServicePagination

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), HasCapability('billing.manage_services')()]
        return [IsAuthenticated(), HasCapability('billing.view', 'services.view')()]

    def get_queryset(self):
        qs = Service.objects.all()
        params = self.request.query_params
        if (category := params.get('category')) in Service.Category.values:
            qs = qs.filter(category=category)
        if (coding_system := params.get('coding_system')) in Service.CodingSystem.values:
            qs = qs.filter(coding_system=coding_system)
        if params.get('status') == 'active':
            qs = qs.filter(is_active=True)
        elif params.get('status') == 'inactive':
            qs = qs.filter(is_active=False)
        if params.get('active_only') == 'true':
            qs = qs.filter(is_active=True)
        # A unique tie-breaker keeps page boundaries stable when two services share a name.
        return qs.order_by('name', 'id')


class ServiceDetailView(generics.RetrieveUpdateAPIView):
    """GET (billing.view) · PATCH (billing.manage_services). No DELETE: deactivate instead."""

    queryset = Service.objects.all()
    serializer_class = ServiceSerializer
    http_method_names = ['get', 'patch', 'head', 'options']

    def get_permissions(self):
        cap = 'billing.manage_services' if self.request.method == 'PATCH' else 'billing.view'
        return [IsAuthenticated(), HasCapability(cap)()]

    def partial_update(self, request, *args, **kwargs):
        service = self.get_object()
        serializer = ServiceSerializer(service, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(ServiceSerializer(service).data)


# --------------------------------------------------------------------------- invoices (staff)

class InvoiceListCreateView(generics.ListCreateAPIView):
    """
    GET  /api/invoices/?patient=&status=   (billing.view)
    POST /api/invoices/                     create an invoice (billing.create_invoice)
    """

    pagination_class = BillingPagination

    def get_permissions(self):
        cap = 'billing.create_invoice' if self.request.method == 'POST' else 'billing.view'
        return [IsAuthenticated(), HasCapability(cap)()]

    def get_queryset(self):
        qs = Invoice.objects.select_related('patient', 'issued_by__user')
        params = self.request.query_params
        if patient_id := params.get('patient'):
            qs = qs.filter(patient_id=patient_id)
        if (invoice_status := params.get('status')) in Invoice.Status.values:
            qs = qs.filter(status=invoice_status)
        if search := params.get('search', '').strip():
            qs = qs.filter(Q(invoice_no__icontains=search) | Q(patient__mrn__icontains=search)
                          | Q(patient__first_name__icontains=search) | Q(patient__last_name__icontains=search))
        return qs

    def get_serializer_class(self):
        return InvoiceCreateSerializer if self.request.method == 'POST' else InvoiceListSerializer

    def create(self, request, *args, **kwargs):
        serializer = InvoiceCreateSerializer(
            data=request.data,
            context={'issued_by': get_staff_profile(request.user), 'issue_date': None},
        )
        serializer.is_valid(raise_exception=True)
        invoice = serializer.save()
        return Response(InvoiceDetailSerializer(invoice).data, status=status.HTTP_201_CREATED)


class InvoiceDetailView(generics.RetrieveAPIView):
    """GET /api/invoices/<id>/ (billing.view)."""

    queryset = Invoice.objects.select_related('patient', 'issued_by__user').prefetch_related(
        'items__service', 'payments__received_by__user')
    serializer_class = InvoiceDetailSerializer
    permission_classes = [IsAuthenticated, HasCapability('billing.view')]


class InvoiceCancelView(APIView):
    """POST /api/invoices/<id>/cancel/ (billing.create_invoice)."""

    permission_classes = [IsAuthenticated, HasCapability('billing.create_invoice')]

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk)
        try:
            invoice.cancel()
        except Exception as exc:  # ValidationError
            raise _as_drf_error(exc)
        return Response(InvoiceDetailSerializer(invoice).data)


class PaymentCreateView(APIView):
    """POST /api/invoices/<id>/payments/ {amount, method} (billing.record_payment)."""

    permission_classes = [IsAuthenticated, HasCapability('billing.record_payment')]

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk)
        serializer = PaymentCreateSerializer(
            data=request.data, context={'invoice': invoice, 'received_by': get_staff_profile(request.user)})
        serializer.is_valid(raise_exception=True)
        payment = serializer.save()
        invoice.refresh_from_db()
        return Response(
            {'payment': PaymentSerializer(payment).data, 'invoice': InvoiceDetailSerializer(invoice).data},
            status=status.HTTP_201_CREATED,
        )


class PatientInvoicesView(generics.ListAPIView):
    """GET /api/patients/<id>/invoices/ (billing.view): one patient's balance & history."""

    serializer_class = InvoiceListSerializer
    permission_classes = [IsAuthenticated, HasCapability('billing.view')]

    def get_queryset(self):
        return Invoice.objects.filter(patient_id=self.kwargs['pk']).select_related('patient')

    def list(self, request, *args, **kwargs):
        patient = get_object_or_404(Patient, pk=self.kwargs['pk'])
        invoices = self.get_queryset()
        outstanding = sum((inv.total_amount - inv.paid_amount() for inv in invoices
                          if inv.status in Invoice.OPEN_STATUSES), start=0)
        return Response({
            'patient': {'id': patient.pk, 'mrn': patient.mrn, 'name': patient.full_name},
            'outstanding_balance': outstanding,
            'invoices': InvoiceListSerializer(invoices, many=True).data,
        })


# --------------------------------------------------------------------------- patient portal

class MyInvoicesView(generics.ListAPIView):
    """GET /api/invoices/me/ (self.invoices): the signed-in patient's own invoices & balance."""

    serializer_class = InvoiceListSerializer
    permission_classes = [IsAuthenticated, HasCapability('self.invoices')]

    def get_queryset(self):
        return Invoice.objects.filter(patient__user=self.request.user)

    def list(self, request, *args, **kwargs):
        invoices = self.get_queryset()
        outstanding = sum((inv.total_amount - inv.paid_amount() for inv in invoices
                          if inv.status in Invoice.OPEN_STATUSES), start=0)
        return Response({
            'outstanding_balance': outstanding,
            'invoices': InvoiceListSerializer(invoices, many=True).data,
        })


class MyInvoiceDetailView(generics.RetrieveAPIView):
    """GET /api/invoices/me/<id>/ (self.invoices): only the signed-in patient's own invoice."""

    serializer_class = InvoiceDetailSerializer
    permission_classes = [IsAuthenticated, HasCapability('self.invoices')]

    def get_queryset(self):
        return Invoice.objects.filter(patient__user=self.request.user).prefetch_related(
            'items__service', 'payments')

    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        response.data['online_payment_available'] = paymob.is_configured()
        return response


# --------------------------------------------------------------------------- online payment (Paymob)

class MyInvoicePayOnlineView(APIView):
    """
    POST /api/invoices/me/<id>/pay-online/ (self.invoices): start paying the balance of an own
    invoice through Paymob. Returns {checkout_url}; the frontend sends the browser there.
    """

    permission_classes = [IsAuthenticated, HasCapability('self.invoices')]

    def post(self, request, pk):
        invoice = get_object_or_404(Invoice, pk=pk, patient__user=request.user)
        callback_base = settings.PAYMOB['CALLBACK_BASE_URL'].rstrip('/')
        try:
            payment, url = paymob.start_online_payment(
                invoice,
                redirection_url=request.build_absolute_uri(reverse('paymob_return')),
                notification_url=f"{callback_base}{reverse('paymob_callback')}" if callback_base else '',
            )
        except paymob.NotPayable as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except paymob.PaymobError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({'checkout_url': url, 'payment': PaymentSerializer(payment).data},
                        status=status.HTTP_201_CREATED)


class PaymobCallbackView(APIView):
    """POST /api/payments/paymob/callback/?hmac=... : Paymob's server-to-server transaction callback."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        obj = data.get('obj')
        if data.get('type') != 'TRANSACTION' or not isinstance(obj, dict):
            return Response({'detail': 'Ignored.'})  # e.g. TOKEN callbacks: nothing to record
        if not paymob.signature_ok(paymob.hmac_for_processed(obj), request.query_params.get('hmac')):
            return Response({'detail': 'Invalid signature.'}, status=status.HTTP_403_FORBIDDEN)
        paymob.apply_processed_callback(obj)
        return Response({'detail': 'OK'})


class PaymobReturnView(APIView):
    """
    GET /api/payments/paymob/return/?... : where Paymob sends the browser after checkout. Records the
    (signed) result, then redirects to the invoice page with ?payment=succeeded|failed|pending.
    """

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        frontend = settings.FRONTEND_URL.rstrip('/')
        params = request.query_params.dict()
        if not paymob.signature_ok(paymob.hmac_for_response(params), params.get('hmac')):
            return HttpResponseRedirect(f'{frontend}/my-invoices?payment=unverified')
        payment = paymob.apply_response_callback(params)
        if payment is None:
            return HttpResponseRedirect(f'{frontend}/my-invoices?payment=unknown')
        return HttpResponseRedirect(f'{frontend}/my-invoices/{payment.invoice_id}?payment={payment.status}')


# --------------------------------------------------------------------------- receipts (PDF)

def _as_drf_error(exc):
    from django.core.exceptions import ValidationError as DjangoValidationError
    from rest_framework.exceptions import ValidationError as DRFValidationError

    if isinstance(exc, DjangoValidationError):
        detail = exc.message_dict if hasattr(exc, 'message_dict') else {'non_field_errors': exc.messages}
        return DRFValidationError(detail)
    return DRFValidationError({'non_field_errors': [str(exc)]})


def _render_receipt_pdf(payment):
    """A one-page branded PDF receipt for a succeeded or refunded payment."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm
    from reportlab.pdfgen import canvas

    teal = colors.HexColor('#11707b')
    soft = colors.HexColor('#e8f3f4')
    ink = colors.HexColor('#1f2933')
    muted = colors.HexColor('#6b7780')
    rule = colors.HexColor('#d5dde0')

    invoice = payment.invoice
    patient = invoice.patient
    refunded = payment.status == Payment.Status.REFUNDED

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    left, right = 2 * cm, width - 2 * cm

    # Header band
    band = 3.4 * cm
    pdf.setFillColor(teal)
    pdf.rect(0, height - band, width, band, stroke=0, fill=1)
    pdf.setFillColor(colors.white)
    pdf.setFont('Helvetica-Bold', 22)
    pdf.drawString(left, height - 1.7 * cm, 'LiverLink')
    pdf.setFont('Helvetica', 10)
    pdf.drawString(left, height - 2.4 * cm, 'Liver Transplant Care Platform')
    pdf.setFont('Helvetica-Bold', 16)
    pdf.drawRightString(right, height - 1.7 * cm, 'PAYMENT RECEIPT')
    pdf.setFont('Helvetica', 10)
    pdf.drawRightString(right, height - 2.4 * cm, payment.receipt_no)

    y = height - band - 1.4 * cm

    # Amount card
    card_h = 2.6 * cm
    pdf.setFillColor(soft)
    pdf.roundRect(left, y - card_h, right - left, card_h, 8, stroke=0, fill=1)
    pdf.setFillColor(muted)
    pdf.setFont('Helvetica', 9)
    pdf.drawString(left + 0.7 * cm, y - 0.8 * cm, 'AMOUNT REFUNDED' if refunded else 'AMOUNT PAID')
    pdf.setFillColor(ink)
    pdf.setFont('Helvetica-Bold', 24)
    pdf.drawString(left + 0.7 * cm, y - 1.9 * cm, f'{payment.amount:,.2f} EGP')
    badge = payment.get_status_display().upper()
    pdf.setFont('Helvetica-Bold', 9)
    badge_w = pdf.stringWidth(badge, 'Helvetica-Bold', 9) + 0.8 * cm
    pdf.setFillColor(colors.HexColor('#b45309') if refunded else teal)
    pdf.roundRect(right - 0.7 * cm - badge_w, y - 1.3 * cm, badge_w, 0.7 * cm, 4, stroke=0, fill=1)
    pdf.setFillColor(colors.white)
    pdf.drawCentredString(right - 0.7 * cm - badge_w / 2, y - 1.08 * cm, badge)
    y -= card_h + 1 * cm

    # Details, two columns
    paid_at = payment.paid_at.strftime('%Y-%m-%d %H:%M') if payment.paid_at else '—'
    received = '—'
    if payment.received_by:
        staff = payment.received_by
        received = staff.user.get_full_name() or staff.user.username
    columns = [
        [('Patient', patient.full_name), ('MRN', patient.mrn), ('Invoice No', invoice.invoice_no)],
        [('Payment method', payment.get_method_display()), ('Paid at', paid_at), ('Received by', received)],
    ]
    col_x = [left, left + (right - left) / 2 + 0.3 * cm]
    for x, fields in zip(col_x, columns):
        row_y = y
        for label, value in fields:
            pdf.setFillColor(muted)
            pdf.setFont('Helvetica', 8.5)
            pdf.drawString(x, row_y, label.upper())
            pdf.setFillColor(ink)
            pdf.setFont('Helvetica-Bold', 11)
            pdf.drawString(x, row_y - 0.55 * cm, str(value))
            row_y -= 1.5 * cm
    y -= 4.5 * cm

    # Invoice items
    pdf.setFillColor(teal)
    pdf.setFont('Helvetica-Bold', 11)
    pdf.drawString(left, y, 'Invoice items')
    y -= 0.4 * cm
    pdf.setStrokeColor(teal)
    pdf.setLineWidth(1.2)
    pdf.line(left, y, right, y)
    y -= 0.65 * cm
    pdf.setFillColor(muted)
    pdf.setFont('Helvetica-Bold', 8.5)
    pdf.drawString(left, y, 'SERVICE')
    pdf.drawRightString(right - 7 * cm, y, 'QTY')
    pdf.drawRightString(right - 3.5 * cm, y, 'UNIT PRICE')
    pdf.drawRightString(right, y, 'TOTAL')
    y -= 0.25 * cm
    pdf.setStrokeColor(rule)
    pdf.setLineWidth(0.6)
    pdf.line(left, y, right, y)
    y -= 0.6 * cm
    pdf.setFillColor(ink)
    pdf.setFont('Helvetica', 10)
    items = list(invoice.items.select_related('service'))
    for item in items[:12]:
        pdf.drawString(left, y, item.service.name[:46])
        pdf.drawRightString(right - 7 * cm, y, str(item.quantity))
        pdf.drawRightString(right - 3.5 * cm, y, f'{item.unit_price:,.2f}')
        pdf.drawRightString(right, y, f'{item.line_total:,.2f}')
        y -= 0.5 * cm
        pdf.line(left, y + 0.2 * cm, right, y + 0.2 * cm)
        y -= 0.2 * cm
    if len(items) > 12:
        pdf.setFillColor(muted)
        pdf.drawString(left, y, f'+ {len(items) - 12} more items on the invoice')
        y -= 0.6 * cm
    y -= 0.2 * cm
    pdf.setFillColor(ink)
    pdf.setFont('Helvetica', 10)
    pdf.drawRightString(right - 3.5 * cm, y, 'Invoice total')
    pdf.drawRightString(right, y, f'{invoice.total_amount:,.2f} EGP')
    y -= 0.6 * cm
    pdf.setFont('Helvetica-Bold', 11)
    pdf.setFillColor(teal)
    pdf.drawRightString(right - 3.5 * cm, y, 'This receipt')
    pdf.drawRightString(right, y, f'{payment.amount:,.2f} EGP')

    # Footer
    pdf.setStrokeColor(rule)
    pdf.line(left, 2.4 * cm, right, 2.4 * cm)
    pdf.setFillColor(muted)
    pdf.setFont('Helvetica', 9)
    pdf.drawCentredString(width / 2, 1.8 * cm, 'Thank you. Please keep this receipt for your records.')
    pdf.setFont('Helvetica', 8)
    pdf.drawCentredString(width / 2, 1.3 * cm, 'Computer-generated receipt, valid without a signature.')
    pdf.showPage()
    pdf.save()
    buffer.seek(0)
    return buffer


class _ReceiptViewMixin:
    def get_payment(self):
        raise NotImplementedError

    def get(self, request, *args, **kwargs):
        payment = self.get_payment()
        if payment.status not in Payment.RECEIPT_STATUSES:  # pending / failed online payments
            raise Http404
        buffer = _render_receipt_pdf(payment)
        return FileResponse(buffer, as_attachment=True, filename=f'{payment.receipt_no}.pdf',
                            content_type='application/pdf')


class ReceiptPDFView(_ReceiptViewMixin, APIView):
    """GET /api/payments/<id>/receipt/ (billing.view): staff download of any receipt."""

    permission_classes = [IsAuthenticated, HasCapability('billing.view')]

    def get_payment(self):
        return get_object_or_404(Payment.objects.select_related(
            'invoice__patient', 'received_by__user'), pk=self.kwargs['pk'])


class MyReceiptPDFView(_ReceiptViewMixin, APIView):
    """GET /api/payments/me/<id>/receipt/ (self.invoices): own receipt only."""

    permission_classes = [IsAuthenticated, HasCapability('self.invoices')]

    def get_payment(self):
        payment = Payment.objects.select_related('invoice__patient', 'received_by__user').filter(
            pk=self.kwargs['pk'], invoice__patient__user=self.request.user).first()
        if payment is None:
            raise Http404
        return payment
