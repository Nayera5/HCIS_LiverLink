"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path
from rest_framework_simplejwt.views import TokenRefreshView

from apps.accounts.views import AuditedTokenObtainPairView

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/auth/token/', AuditedTokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/auth/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    # Accounts (Person 1): logout, me, passwords, user management.
    path('api/', include('apps.accounts.urls')),
    # Patient & donor registry (Person 1): patients, self-registration, own record.
    path('api/', include('apps.registry.urls')),
    # Laboratory (Module 5): orders, pending tests, results, trends.
    path('api/', include('apps.labs.urls')),
    # Prescriptions & treatment plans (Module 6): drug catalog, e-prescriptions, medication lists, plans.
    path('api/', include('apps.prescriptions.urls')),
    # EMR (module 4): encounters, history, diagnoses, vitals, documents.
    path('api/emr/', include('apps.emr.urls')),
    # Appointment & scheduling (module 3): doctor schedules, free slots, appointments.
    path('api/scheduling/', include('apps.scheduling.urls')),
    path('api/', include('apps.billing.urls')),
    path('api/', include('apps.notifications.urls')),
    # Transplant case management and follow-up (modules 11-12, Person 4).
    path('api/transplant/', include('apps.transplant.urls')),
    # Radiology (module 7): imaging orders.
    path('api/radiology/', include('apps.radiology.urls')),
    path('api/ai/', include('apps.ai_analysis.urls')),
    # Clinical decision support (module 10): assessments, alerts, thresholds.
    path('api/cdss/', include('apps.cdss.urls')),
    # Reporting & analytics (module 15): read-only reports with CSV/PDF export.
    path('api/', include('apps.reporting.urls')),
    # HL7 interoperability (module 16): message monitor.
    path('api/', include('apps.hl7.urls')),
]
