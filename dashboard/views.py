from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from barcode_app.models import ShippingLabelData,DuplicateBarcodeException
from user.models import CustomUser
from location.models import Location
from django.http import JsonResponse
from django import forms
from django.db.models import Count,Q
import json

@login_required(login_url='authentication/login')
def index_and_form_handler(request):
    # --- 1. Fetch Counts from the Database ---
    
    # A. Total Shipping Labels Generated
    total_labels = ShippingLabelData.objects.count()

    # B. Total Exceptions (e.g., Duplicate Barcodes)
    # Assuming DuplicateBarcodeException is the model that tracks exceptions
    total_exceptions = DuplicateBarcodeException.objects.count()
    
    # C. Total Employees (CustomUser count)
    # You might want to filter this by staff/active users, but we'll count all for now.
    total_employees = CustomUser.objects.count()
    # --- 2. Fetch Location-wise Statistics for the Chart ---
    # We annotate each location with the count of labels for each status
    # Location-wise aggregation using 'shipping_location'
    # Location-wise aggregation
    location_stats = list(Location.objects.annotate(
        printed=Count('shipping_location', filter=Q(shipping_location__print_download_status=1)),
        not_printed=Count('shipping_location', filter=Q(shipping_location__print_download_status=0)),
        go_to_print=Count('shipping_location', filter=Q(shipping_location__print_download_status=2))
    ).values('name', 'printed', 'not_printed', 'go_to_print'))

    # --- 2. Prepare Context Dictionary ---
    context = {
        'total_labels': total_labels,
        'total_exceptions': total_exceptions,
        'total_employees': total_employees,
        'chart_data_json': json.dumps(location_stats), 
    }
    
    # --- 3. Render the template with the context ---
    return render(request, 'dashboard/index.html', context)