"""An invoice as a PDF file: made by WeasyPrint where it is installed (a Linux server with Pango);
otherwise the print page opens and the browser's "Save as PDF" makes the file."""

from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string

from apps.core import platform


def invoice_context(invoice) -> dict:
    payment = invoice.payments.filter(status="succeeded").order_by("-paid_at").first()
    return {
        "invoice": invoice,
        "payment": payment,
        "seller": [line for line in (platform.value("invoice_from") or "").splitlines() if line.strip()],
        "support_email": platform.value("support_email"),
        "support_phone": platform.value("support_phone"),
        **platform.brand(),
    }


def invoice_response(request, invoice, *, download: bool) -> HttpResponse:
    context = {**invoice_context(invoice), "auto_print": not download, "for_pdf": False}
    if download:
        try:
            from weasyprint import HTML  # noqa: PLC0415 - optional: only where it is installed
        except ImportError:
            context["auto_print"] = True
        else:
            html = render_to_string(
                "billing/invoice_print.html", {**context, "for_pdf": True}, request=request
            )
            pdf = HTML(string=html, base_url=settings.SITE_URL).write_pdf()
            response = HttpResponse(pdf, content_type="application/pdf")
            response["Content-Disposition"] = f'attachment; filename="{invoice.number}.pdf"'
            return response
    return HttpResponse(render_to_string("billing/invoice_print.html", context, request=request))
