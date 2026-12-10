import { Suspense, lazy } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import AuthProvider from './auth/AuthProvider'
import { PublicOnly, RequireAuth, RequireCapability } from './auth/guards'
import AppShell from './components/layout/AppShell'
import AppointmentsPage from './pages/Appointments/AppointmentsPage'
import BookAppointmentPage from './pages/Appointments/BookAppointmentPage'
import AlertInboxPage from './pages/CDSS/AlertInboxPage'
import DecisionSupportPage from './pages/CDSS/DecisionSupportPage'
import ThresholdsPage from './pages/CDSS/ThresholdsPage'
import SchedulePage from './pages/Appointments/SchedulePage'
import AuditLogsPage from './pages/AuditLogs/AuditLogsPage'
import TransplantCasesPage from './pages/Transplant/TransplantCasesPage'
import TransplantCaseDetailPage from './pages/Transplant/TransplantCaseDetailPage'
import TransplantReferralPage from './pages/Transplant/TransplantReferralPage'
import FollowUpDashboard from './pages/FollowUp/FollowUpDashboard'
import FollowUpPlanDetailPage from './pages/FollowUp/FollowUpPlanDetailPage'
import ForgotPasswordPage from './pages/Auth/ForgotPasswordPage'
import RegisterPage from './pages/Auth/RegisterPage'
import ResetPasswordPage from './pages/Auth/ResetPasswordPage'
import InvoiceCreatePage from './pages/Billing/InvoiceCreatePage'
import InvoiceDetailPage from './pages/Billing/InvoiceDetailPage'
import InvoicesPage from './pages/Billing/InvoicesPage'
import ServiceCatalogPage from './pages/Billing/ServiceCatalogPage'
import DashboardPage from './pages/Dashboard/DashboardPage'
import DonorApplicationCreatePage from './pages/DonorApplications/DonorApplicationCreatePage'
import DonorApplicationDetailPage from './pages/DonorApplications/DonorApplicationDetailPage'
import DonorApplicationsPage from './pages/DonorApplications/DonorApplicationsPage'
import EncounterPage from './pages/EMR/EncounterPage'
import MedicalRecordPage from './pages/EMR/MedicalRecordPage'
import HL7MonitorPage from './pages/HL7/HL7MonitorPage'
import ImagingOrderCreatePage from './pages/Imaging/ImagingOrderCreatePage'
import ImagingOrderDetailPage from './pages/Imaging/ImagingOrderDetailPage'
import ImagingOrdersPage from './pages/Imaging/ImagingOrdersPage'
import ImagingSlotsPage from './pages/Imaging/ImagingSlotsPage'
import NotFoundPage from './pages/Errors/NotFoundPage'
import LoginRoute from './pages/Login/LoginRoute'
import NotificationsPage from './pages/Notifications/NotificationsPage'
import PatientDetailPage from './pages/Patients/PatientDetailPage'
import PatientRegisterPage from './pages/Patients/PatientRegisterPage'
import PatientsPage from './pages/Patients/PatientsPage'
import LabOrderDetailPage from './pages/Labs/LabOrderDetailPage'
import LabOrdersPage from './pages/Labs/LabOrdersPage'
import MyLabResultsPage from './pages/Labs/MyLabResultsPage'
import PendingTestsPage from './pages/Labs/PendingTestsPage'
import MyAppointmentsPage from './pages/Portal/MyAppointmentsPage'
import MyFollowUpPage from './pages/Portal/MyFollowUpPage'
import MyConsentsPage from './pages/Portal/MyConsentsPage'
import MyDonorApplicationsPage from './pages/Portal/MyDonorApplicationsPage'
import MyMedicalRecordPage from './pages/Portal/MyMedicalRecordPage'
import MyImagingPage from './pages/Portal/MyImagingPage'
import MyInvoiceDetailPage from './pages/Portal/MyInvoiceDetailPage'
import MyInvoicesPage from './pages/Portal/MyInvoicesPage'
import MyMedicationsPage from './pages/Prescriptions/MyMedicationsPage'
import MyTreatmentPlansPage from './pages/Prescriptions/MyTreatmentPlansPage'
import PlanReviewsPage from './pages/Prescriptions/PlanReviewsPage'
import ProfilePage, { AccessInfoPage } from './pages/Profile/ProfilePage'
import ServicesPage from './pages/Services/ServicesPage'
import ReportsPage from './pages/Reports/ReportsPage'
import { REPORT_CAPABILITIES } from './pages/Reports/reportDisplay'
import UserCreatePage from './pages/Users/UserCreatePage'
import UserDetailPage from './pages/Users/UserDetailPage'
import UsersPage from './pages/Users/UsersPage'
import ViewerErrorBoundary, { ViewerLoading } from './pages/Imaging/ViewerErrorBoundary'

// The DICOM viewer pulls in Cornerstone3D (WebGL, vtk.js, web workers): loaded only when it is opened.
const DicomStudyViewerPage = lazy(() => import('./pages/Imaging/DicomStudyViewerPage'))

/*
 * Routes. Pages inside <RequireAuth> use the app shell (sidebar + top bar).
 * Each module adds its pages here; wrap them in <RequireCapability> to match the backend rules.
 */
function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </BrowserRouter>
  )
}

function AppRoutes() {
  const location = useLocation()
  const backgroundLocation = location.state?.backgroundLocation
  const viewerPage = (
    <ViewerErrorBoundary>
      <Suspense fallback={<ViewerLoading />}>
        <DicomStudyViewerPage />
      </Suspense>
    </ViewerErrorBoundary>
  )

  return (
    <>
      <div aria-hidden={Boolean(backgroundLocation)} inert={Boolean(backgroundLocation)}>
        <Routes location={backgroundLocation || location}>
          <Route path="/login" element={<LoginRoute />} />
          <Route element={<PublicOnly />}>
            <Route path="/register" element={<RegisterPage />} />
            <Route path="/forgot-password" element={<ForgotPasswordPage />} />
            <Route path="/reset-password" element={<ResetPasswordPage />} />
          </Route>

          <Route element={<RequireAuth />}>
            {/* DICOM viewer: a full-screen workspace of its own, outside the app shell (no sidebar / top bar).
                Same-tab navigation keeps the previous route mounted beneath it. */}
            <Route element={<RequireCapability capability="imaging.view" />}>
              <Route path="imaging/studies/:studyId/viewer" element={viewerPage} />
            </Route>

            <Route element={<AppShell />}>
              <Route index element={<DashboardPage />} />
              <Route path="profile" element={<ProfilePage />} />
              <Route path="access-info" element={<AccessInfoPage />} />
              <Route path="notifications" element={<NotificationsPage />} />

              <Route element={<RequireCapability capability="patients.view" />}>
                <Route path="patients" element={<PatientsPage />} />
                <Route path="patients/:id" element={<PatientDetailPage />} />
              </Route>
              <Route element={<RequireCapability capability="patients.register" />}>
                <Route path="patients/new" element={<PatientRegisterPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.donor_applications" />}>
                <Route path="my-donor-applications" element={<MyDonorApplicationsPage />} />
              </Route>
              <Route element={<RequireCapability capability="services.view" />}>
                <Route path="services" element={<ServicesPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.invoices" />}>
                <Route path="my-invoices" element={<MyInvoicesPage />} />
                <Route path="my-invoices/:id" element={<MyInvoiceDetailPage />} />
               </Route>
              <Route element={<RequireCapability capability="self.consents" />}>
                <Route path="my-consents" element={<MyConsentsPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.medical_records" />}>
                <Route path="my-medical-record" element={<MyMedicalRecordPage />} />
                <Route path="my-medical-record/encounters/:id" element={<EncounterPage portal />} />
              </Route>

              <Route element={<RequireCapability capability="self.appointments" />}>
                <Route path="my-appointments" element={<MyAppointmentsPage />} />
                <Route path="my-appointments/new" element={<BookAppointmentPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.followup" />}>
                <Route path="my-followup" element={<MyFollowUpPage />} />
              </Route>

              <Route element={<RequireCapability capability="appointments.view" />}>
                <Route path="appointments" element={<AppointmentsPage />} />
              </Route>
              <Route element={<RequireCapability capability="appointments.book_any" />}>
                <Route path="appointments/new" element={<BookAppointmentPage />} />
              </Route>
              <Route element={<RequireCapability capability={['schedules.manage_own', 'schedules.manage_all']} />}>
                <Route path="schedule" element={<SchedulePage />} />
              </Route>

              <Route element={<RequireCapability capability="emr.view" />}>
                <Route path="patients/:id/medical-record" element={<MedicalRecordPage />} />
                <Route path="encounters/:id" element={<EncounterPage />} />
              </Route>

              <Route element={<RequireCapability capability="cdss.view" />}>
                <Route path="patients/:id/decision-support" element={<DecisionSupportPage />} />
                <Route path="cdss/alerts" element={<AlertInboxPage />} />
              </Route>
              <Route element={<RequireCapability capability="cdss.thresholds" />}>
                <Route path="admin/cdss-thresholds" element={<ThresholdsPage />} />
              </Route>

              <Route element={<RequireCapability capability="donor_applications.view" />}>
                <Route path="donor-applications" element={<DonorApplicationsPage />} />
                <Route path="donor-applications/:id" element={<DonorApplicationDetailPage />} />
              </Route>
              <Route element={<RequireCapability capability="donor_applications.submit_on_behalf" />}>
                <Route path="donor-applications/new" element={<DonorApplicationCreatePage />} />
              </Route>

              <Route element={<RequireCapability capability="billing.view" />}>
                <Route path="billing/services" element={<ServiceCatalogPage />} />
                <Route path="billing/invoices" element={<InvoicesPage />} />
                <Route path="billing/invoices/:id" element={<InvoiceDetailPage />} />
              </Route>
              <Route element={<RequireCapability capability="billing.create_invoice" />}>
                <Route path="billing/invoices/new" element={<InvoiceCreatePage />} />
              </Route>

              <Route element={<RequireCapability capability="imaging.view" />}>
                <Route path="imaging/orders" element={<ImagingOrdersPage />} />
                <Route path="imaging/orders/:id" element={<ImagingOrderDetailPage />} />
              </Route>
              <Route element={<RequireCapability capability="imaging.manage" />}>
                <Route path="imaging/slots" element={<ImagingSlotsPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.imaging_orders" />}>
                <Route path="my-imaging" element={<MyImagingPage />} />
              </Route>
              <Route element={<RequireCapability capability="imaging.order" />}>
                <Route path="imaging/orders/new" element={<ImagingOrderCreatePage />} />
              </Route>

              <Route element={<RequireCapability capability="labs.view" />}>
                <Route path="lab/orders" element={<LabOrdersPage />} />
                <Route path="lab/orders/:id" element={<LabOrderDetailPage />} />
                <Route path="lab/pending" element={<PendingTestsPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.lab_results" />}>
                <Route path="my-results" element={<MyLabResultsPage />} />
                <Route path="my-lab-orders" element={<Navigate to="/my-results?tab=orders" replace />} />
              </Route>

              <Route element={<RequireCapability capability="treatment_plans.view" />}>
                <Route path="rx/reviews" element={<PlanReviewsPage />} />
              </Route>
              <Route element={<RequireCapability capability="self.medications" />}>
                <Route path="my-medications" element={<MyMedicationsPage />} />
                <Route path="my-treatment-plans" element={<MyTreatmentPlansPage />} />
              </Route>

              <Route element={<RequireCapability capability={REPORT_CAPABILITIES} />}>
                <Route path="reports" element={<ReportsPage />} />
              </Route>

              <Route element={<RequireCapability capability="users.manage" />}>
                <Route path="admin/users" element={<UsersPage />} />
                <Route path="admin/users/new" element={<UserCreatePage />} />
                <Route path="admin/users/:id" element={<UserDetailPage />} />
              </Route>
              <Route element={<RequireCapability capability="audit.view" />}>
                <Route path="admin/audit-logs" element={<AuditLogsPage />} />
              </Route>
              <Route element={<RequireCapability capability="hl7.monitor" />}>
                <Route path="admin/hl7-messages" element={<HL7MonitorPage />} />
              </Route>

              <Route element={<RequireCapability capability="transplant.view" />}>
                <Route path="transplant" element={<TransplantCasesPage />} />
                <Route path="transplant/cases/:id" element={<TransplantCaseDetailPage />} />
              </Route>
              <Route element={<RequireCapability capability="transplant.refer" />}>
                <Route path="transplant/new" element={<TransplantReferralPage />} />
              </Route>
              <Route element={<RequireCapability capability="transplant.view_followup" />}>
                <Route path="followup" element={<FollowUpDashboard />} />
                <Route path="followup/plans/:id" element={<FollowUpPlanDetailPage />} />
              </Route>

              <Route path="*" element={<NotFoundPage />} />
            </Route>
          </Route>
        </Routes>
      </div>
      {backgroundLocation && (
        <Routes>
          <Route element={<RequireAuth />}>
            <Route element={<RequireCapability capability="imaging.view" />}>
              <Route path="imaging/studies/:studyId/viewer" element={viewerPage} />
            </Route>
          </Route>
        </Routes>
      )}
    </>
  )
}

export default App
