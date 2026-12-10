from django.urls import path

from . import views

# Mounted under /api/radiology/ in config/urls.py.
urlpatterns = [
    path("dicom-upload/", views.DicomUploadView.as_view(), name="dicom_upload"),
    path("dicom-upload-zip/", views.DicomZipUploadView.as_view(), name="dicom_upload_zip"),
    path("dicom-studies/unassigned/", views.UnassignedDicomStudyListView.as_view(), name="unassigned_dicom_studies"),
    path("dicom-studies/<int:study_id>/", views.DicomStudyDetailView.as_view(), name="dicom_study_detail"),
    path("patients/<int:patient_id>/dicom-studies/", views.DicomStudyListView.as_view(), name="dicom_study_list"),
    path("dicom-instances/<int:instance_id>/preview/", views.DicomPreviewView.as_view(), name="dicom_preview"),
    path("dicom-instances/<int:instance_id>/info/", views.DicomInfoView.as_view(), name="dicom_info"),
    path("dicom-instances/<int:instance_id>/download/", views.DicomDownloadView.as_view(), name="dicom_download"),
    path("dicom-instances/<int:instance_id>/", views.DicomInstanceDeleteView.as_view(), name="dicom_instance_delete"),
    path("orders/", views.ImagingOrderListCreateView.as_view(), name="imaging_order_list"),
    path("orders/<int:pk>/", views.ImagingOrderDetailView.as_view(), name="imaging_order_detail"),
    path("orders/<int:pk>/status/", views.ImagingOrderStatusView.as_view(), name="imaging_order_status"),
    path("orders/<int:pk>/slots/", views.OrderSlotsView.as_view(), name="imaging_order_slots"),
    path("orders/<int:pk>/booking/", views.OrderBookingView.as_view(), name="imaging_booking"),
    path("orders/<int:pk>/booking/cancel/", views.OrderBookingView.as_view(action="cancel"),
         name="imaging_booking_cancel"),
    path("orders/<int:pk>/booking/no-show/", views.OrderBookingView.as_view(action="no_show"),
         name="imaging_booking_no_show"),
    path("orders/<int:pk>/remind/", views.OrderRemindView.as_view(), name="imaging_remind"),
    path("my-orders/", views.MyOrdersView.as_view(), name="my_imaging_orders"),
    path("my-orders/<int:pk>/slots/", views.MyOrderSlotsView.as_view(), name="my_imaging_slots"),
    path("my-orders/<int:pk>/booking/", views.MyOrderBookingView.as_view(), name="my_imaging_booking"),
    path("my-orders/<int:pk>/booking/cancel/", views.MyOrderBookingView.as_view(action="cancel"),
         name="my_imaging_booking_cancel"),
    path("rooms/", views.ImagingRoomChoicesView.as_view(), name="imaging_room_choices"),
    path("slots/", views.ImagingSlotListCreateView.as_view(), name="imaging_slot_list"),
    path("slots/<int:pk>/", views.ImagingSlotDetailView.as_view(), name="imaging_slot_detail"),
]
