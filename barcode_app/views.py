import os
import json
from django.shortcuts import render, redirect
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import get_object_or_404
from django.http import JsonResponse, FileResponse, Http404
from .models import ShippingLabelData, ScannedBarcode, DuplicateBarcodeException, Location
from PIL import Image, ImageOps, ImageEnhance,ImageFilter
from pyzbar.pyzbar import decode
import fitz
from django.conf import settings
from django.db import transaction
from datetime import datetime
from io import BytesIO
from django.db.models import Prefetch
from django.db.models.query import QuerySet
from .decorators import get_user_permissions # Import the new functions
from django.conf import settings
from django.core.files.base import ContentFile
from io import BytesIO
from django.core.files.storage import default_storage
import time 
import re 
from django.core.files.uploadedfile import UploadedFile # Needed for type hinting in comments

# --- View Functions (No change) ---
def index(request):
    user = request.user 
    user_permissions = get_user_permissions(user,'upload')
 
    if user_permissions['can_view']:
        upload_path = None
        user_instance = request.user if request.user.is_authenticated else None
        # Check if the user is logged in and has a location linked to their profile.
        if user.is_authenticated and user.location_id:
            try:
                # Assuming 'location_id' is the ForeignKey field on your CustomUser model
                location = Location.objects.get(id=user_instance.location_id.id)
                # Ensure the path is a string, not None, for correct JS comparison
                upload_path = location.upload_path if location.upload_path else '' 
            except Location.DoesNotExist:
                pass # Handle case where location doesn't exist
        
        context = { 
            'permissions': user_permissions,
            'upload_path': upload_path
        }
        return render(request, 'barcode_app/index.html', context)
    else:      
        return redirect('unautorized')
 

def exception(request):
    user = request.user 
    user_permissions = get_user_permissions(user,'exception')
    if user_permissions['can_view']:
        context = { 
            'permissions': user_permissions
        }
      
        return render(request, 'barcode_app/exception.html', context)
    else:      
        return redirect('unautorized')
    
def barcodelist(request):
    user = request.user 
    user_permissions = get_user_permissions(user,'barcode_list')
   
    if user_permissions['can_view']:
        user_location = user.location_id if user.is_authenticated else None        
        if user_location:
           
            barcodes = ScannedBarcode.objects.filter(
                shipping_label__location_id=user_location
            ).select_related('shipping_label').order_by('-created_at')
        else:
            barcodes = ScannedBarcode.objects.none()

        context = { 
            'permissions': user_permissions,
            'barcodes': barcodes,
        }
       
        return render(request, 'barcode_app/label_list.html', context)
    else:      
        return redirect('unautorized')
    

def delete_barcode(request, barcode_id):
    user = request.user
    user_permissions = get_user_permissions(user,'barcode_list')
    if user_permissions['can_delete']:
        try:
            # Get the barcode record
                barcode = ScannedBarcode.objects.get(id=barcode_id)
                
              
                barcode.delete()
                return JsonResponse({'success': True, 'message': 'Record deleted successfully.'})
              
                    
        except ScannedBarcode.DoesNotExist:
                return JsonResponse({'success': False, 'message': 'Record not found.'}, status=404)
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=500)
    else:
         return redirect('unautorized')
        
# --- HELPER FUNCTIONS (No change) ---
def is_known_carrier_id(barcode_value):
    """
    Checks if a barcode value matches known, established carrier tracking number formats 
    (UPS, FedEx primary formats) for exclusion.
    """
    cleaned_value = re.sub(r'[^a-zA-Z0-9]', '', barcode_value).upper()
    
    # 1. UPS Tracking Number Pattern (1Z + 16 alphanumeric characters, total 18)
    if cleaned_value.startswith('1Z') and len(cleaned_value) == 18:
        return True
    
    # 2. FedEx Tracking Number Patterns (12 or 15 digits)
    digits_only = re.sub(r'\D', '', barcode_value)
    if len(digits_only) in (12, 15):
        return True
        
    return False

def is_internal_reference(barcode_value):
    """
    Checks if a barcode strictly matches the FIXED internal reference ID pattern:
    12 characters long, starting with 4 capital letters, followed by 8 alphanumeric.
    Example: USAN06BF6N25
    """
    cleaned_value = barcode_value.strip().upper()
    
    # Regex: ^[A-Z]{4}[A-Z0-9]{8}$ (Starts with 4 letters, followed by 8 alphanumeric chars, total 12)
    internal_regex = r'^USA.*'
    
    return bool(re.match(internal_regex, cleaned_value))

# ----------------------------------------------------------------------
# 🛑 NEW REUSABLE CORE PROCESSING FUNCTION 🛑
# Contains the logic previously embedded in upload_pdf (Steps 3, 4, and parts of 2)
# ----------------------------------------------------------------------
def _process_and_save_pdf_page(file_content_buffer, original_filename, user_instance, user_location_pk):
    date_today = datetime.now().date()
    current_year_suffix = datetime.now().strftime('%y')
    
    # Define barcode patterns
    years_to_check = [f"{int(current_year_suffix) - i}-" for i in range(4)]
    year_pattern = "|".join(years_to_check)
    target_pattern = f"^(USA|EOI|{year_pattern})"
    
    # Sanitize the base filename
    base_filename, _ = os.path.splitext(original_filename)
    base_filename = base_filename.replace(' ', '_').replace('.', '_')
    
    file_summary = {'original_filename': original_filename, 'pages_processed': 0, 'page_results': []}
    
    try:
        doc = fitz.open(stream=file_content_buffer.read(), filetype="pdf")
        file_summary['pages_processed'] = len(doc)
        
        for page_index, page in enumerate(doc):
            page_num = page_index + 1
            raw_found_barcodes = [] 
            
            try:
                # --- Barcode Detection Logic ---
                pix = page.get_pixmap(dpi=500) 
                img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                img_gray = ImageOps.grayscale(img)

                variants = [
                    img_gray,
                    ImageOps.autocontrast(img_gray),
                    ImageEnhance.Contrast(img_gray).enhance(3.0),
                    ImageEnhance.Sharpness(img_gray).enhance(2.0),
                    img_gray.point(lambda x: 0 if x < 100 else 255, '1'),
                    img_gray.point(lambda x: 0 if x < 140 else 255, '1'),
                    img_gray.point(lambda x: 0 if x < 180 else 255, '1')
                ]

                for v in variants:
                    scan_img = v.convert("L") if v.mode == '1' else v
                    found = decode(scan_img)
                    for obj in found:
                        barcode_val = obj.data.decode('utf-8').strip()
                        if barcode_val not in raw_found_barcodes:
                            raw_found_barcodes.append(barcode_val)

                filtered_barcodes = [b for b in raw_found_barcodes if re.match(target_pattern, b, re.IGNORECASE)]
                
                # --- Extract Page as PDF bytes ---
                temp_doc = fitz.open()
                temp_doc.insert_pdf(doc, from_page=page_index, to_page=page_index)
                page_bytes = temp_doc.write()
                temp_doc.close()

                unique_id = int(time.time() * 1000)
                new_pdf_filename = f'{base_filename}_P{page_num}_{unique_id}.pdf'

                # --- BRANCHING LOGIC ---

                if not filtered_barcodes:
                    # SCENARIO: No matching barcode found
                    # 1. Save file to the 'pdfs' folder
                    storage_path = f"pdfs/{new_pdf_filename}"
                    saved_full_path = default_storage.save(storage_path, ContentFile(page_bytes))
                    
                    # 2. Create Exception entry
                    DuplicateBarcodeException.objects.create(
                        # Store the relative path (pdfs/filename.pdf) in the file_name column
                        file_name=saved_full_path, 
                        location_id=user_location_pk,
                        # Store the "not found" message in the duplicate_barcode column
                        duplicate_barcode=f"No matching USA/Year barcodes. Found: {', '.join(raw_found_barcodes) if raw_found_barcodes else 'None'}",
                        upload_date=datetime.now(),
                        exception_status='1',
                        created_by=user_instance
                    )
                    
                    file_summary['page_results'].append({
                        'page': page_num, 
                        'status': 'No Barcode Found (Logged to Exception)',
                        'new_file_url': default_storage.url(saved_full_path), 
                        'all_barcodes': raw_found_barcodes
                    })

                else:
                    # SCENARIO: Barcode found -> Check for duplicates
                    new_barcodes = [b for b in filtered_barcodes if not ScannedBarcode.objects.filter(barcode_value=b).exists()]
                    
                    if not new_barcodes:
                        # ALL DUPLICATES: Log only, no file save
                        DuplicateBarcodeException.objects.create(
                            file_name=f"{original_filename} (Page {page_num})",
                            duplicate_barcode=f"Duplicates found: {', '.join(filtered_barcodes)}",                       
                            location_id=user_location_pk,
                            upload_date=datetime.now(),
                            created_by=user_instance
                        )
                        file_summary['page_results'].append({
                            'page': page_num, 'status': 'Skipped (Duplicate)', 
                            'new_file_url': None, 'all_barcodes': filtered_barcodes
                        })
                    else:
                        # SUCCESS: New Barcode Found
                        with transaction.atomic():
                            shipping_label = ShippingLabelData.objects.create(
                                path=ContentFile(page_bytes, name=new_pdf_filename), 
                                location_id=user_location_pk, 
                                user=user_instance,
                                upload_date=date_today,
                                created_by=user_instance,
                                status=1, 
                                print_download_status=0
                            )

                            for b_val in filtered_barcodes:
                                ScannedBarcode.objects.get_or_create(
                                    barcode_value=b_val,
                                    defaults={'shipping_label': shipping_label, 'created_by': user_instance}
                                )
                            
                            file_summary['page_results'].append({
                                'page': page_num, 'status': 'Success',
                                'new_file_url': shipping_label.path.url, 'all_barcodes': filtered_barcodes
                            })

            except Exception as page_e:
                # General page-level error handling
                DuplicateBarcodeException.objects.create(
                    file_name=f"{original_filename} (Page {page_num})",
                    location_id=user_location_pk,
                    upload_date=datetime.now(),
                    created_by=user_instance,
                    duplicate_barcode=f"Processing Error: {str(page_e)}"
                )
                file_summary['page_results'].append({'page': page_num, 'status': 'Error'})
            
        doc.close()
    except Exception as e:
        file_summary['page_results'].append({'page': 'N/A', 'status': f'File Error: {str(e)}'})
        
    return file_summary




@csrf_exempt
def process_folder_files(request):
    """
    Handles request to process PDFs from a server folder path by reading 
    files from the disk and passing them to the core processing function.
    """
    if request.method != 'POST':
        return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)

    try:
        data = json.loads(request.body)
        folder_path = data.get('upload_path')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'Invalid JSON in request body.'}, status=400)

    # 1. Validation and Security Check
    user_instance = request.user if request.user.is_authenticated else None
    if not user_instance or not hasattr(user_instance, 'location_id') or not user_instance.location_id:
        return JsonResponse({'success': False, 'message': 'User has no location so kindly assign the location.'}, status=403)
        
    user_location_pk = user_instance.location_id.id
    
    # The uploaded path must match the user's assigned path for security
    if folder_path != user_instance.location_id.upload_path:
         return JsonResponse({'success': False, 'message': 'Access denied for this path.'}, status=403)
         
    all_results = []
    
    # 2. Scan the Folder and Process Files
    try:
        # Ensure the path exists before attempting to list contents
        if not os.path.isdir(folder_path):
             return JsonResponse({'success': False, 'message': f'Server folder not found: {folder_path}'}, status=404)
             
        for filename in os.listdir(folder_path):
            if filename.lower().endswith('.pdf'):
                full_path = os.path.join(folder_path, filename)
                
                # Use standard file I/O to read the file contents into a BytesIO buffer
                with open(full_path, 'rb') as disk_file:
                    file_buffer = BytesIO(disk_file.read())
                
                # Call the refactored core processing function
                file_summary = _process_and_save_pdf_page(file_buffer, filename, user_instance, user_location_pk)
                all_results.append(file_summary)

    except FileNotFoundError:
        return JsonResponse({'success': False, 'message': f'Server folder not found: {folder_path}'}, status=404)
    except Exception as e:
        # Catch unexpected I/O errors outside of processing loop
        return JsonResponse({'success': False, 'message': f'Error reading server folder: {str(e)}'}, status=500)
    
    return JsonResponse({'total_files_processed': len(all_results), 'results': all_results})


# ----------------------------------------------------------------------
# 4. REVISED upload_pdf (Now Calls the Core Function)
# ----------------------------------------------------------------------
@csrf_exempt
def upload_pdf(request):
    """
    Handles PDF uploads from the client, reads the file content, and passes 
    the buffer to the core processing function.
    """
    if request.method != 'POST':
        return render(request, 'upload.html')

    uploaded_files = request.FILES.getlist('pdf_files')
    user_instance = request.user if request.user.is_authenticated else None

    # 1. User/Location Check & Retrieval
    if user_instance and hasattr(user_instance, 'location_id') and user_instance.location_id:
        user_location_pk = user_instance.location_id.id
    else:
        return JsonResponse({'success': False, 'message': 'User has no location so kindly assign the location.'}, status=403)

    all_results = [] 

    # 2. Process Files Page-wise
    for uploaded_file in uploaded_files:
        filename = uploaded_file.name
        
        # uploaded_file.file is the file handle; we wrap the content in BytesIO for the reusable function
        file_buffer = BytesIO(uploaded_file.read()) 
        
        # Call the refactored core processing function
        file_summary = _process_and_save_pdf_page(file_buffer, filename, user_instance, user_location_pk)
        
        all_results.append(file_summary)

    return JsonResponse({'total_files_processed': len(uploaded_files), 'results': all_results})

# --- Remaining Views (No Change) ---

def results_view(request):
    all_shipping_labels = ShippingLabelData.objects.all().order_by('-id')
    duplicate_exceptions = DuplicateBarcodeException.objects.all().order_by('-upload_date')
    
    return render(request, 'results.html', {
        'labels': all_shipping_labels,
        'exceptions': duplicate_exceptions
    })

def download_pdf(request): 
    user = request.user 
    user_permissions = get_user_permissions(user,'download')
    if user_permissions['can_view']:
        context = { 
            'permissions': user_permissions
        }
        return render(request, 'barcode_app/search.html', context)
    else:      
        return redirect('unautorized')

@csrf_exempt
def print_labels(request):
# ... (original print_labels logic remains unchanged) ...
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            selected_ids = data.get('ids', [])
            
            if not selected_ids:
                return JsonResponse({'success': False, 'message': 'No files selected.'}, status=400)

            with transaction.atomic():
                selected_labels = ShippingLabelData.objects.filter(id__in=selected_ids)
                if not selected_labels.exists():
                    return JsonResponse({'success': False, 'message': 'Selected files not found.'}, status=404)
                
                ShippingLabelData.objects.filter(id__in=selected_ids).update(print_download_status=2)

                merged_pdf_buffer = BytesIO()
                merged_doc = fitz.open()

                for label in selected_labels:
                    try:
                        doc = fitz.open(label.path.path)
                        merged_doc.insert_pdf(doc)
                        doc.close()
                    except Exception:
                        continue 

                merged_doc.save(merged_pdf_buffer)
                merged_doc.close()
                merged_pdf_buffer.seek(0)
                
                response = FileResponse(merged_pdf_buffer, content_type='application/pdf')
                response['Content-Disposition'] = 'inline; filename="merged_barcodes.pdf"'
                return response

        except Exception as e:
            return JsonResponse({'success': False, 'message': f'An error occurred: {str(e)}'}, status=500)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)

@csrf_exempt
def update_print_status(request):
# ... (original update_print_status logic remains unchanged) ...
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            label_id = data.get('id')

            if not label_id:
                return JsonResponse({'success': False, 'message': 'No label ID provided.'}, status=400)

            updated_count = ShippingLabelData.objects.filter(id=label_id).update(print_download_status=1)
            
            if updated_count == 0:
                return JsonResponse({'success': False, 'message': 'Label not found or already updated.'}, status=404)

            return JsonResponse({'success': True, 'message': 'Status updated to Printed.'})

        except Exception as e:
            return JsonResponse({'success': False, 'message': f'An error occurred: {str(e)}'}, status=500)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)

@csrf_exempt
def update_selected_print_status(request):
# ... (original update_selected_print_status logic remains unchanged) ...
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            selected_ids = data.get('ids', [])
            
            if not selected_ids:
                return JsonResponse({'success': False, 'message': 'No files selected.'}, status=400)

            updated_count = ShippingLabelData.objects.filter(id__in=selected_ids).update(print_download_status=1)

            if updated_count == 0:
                return JsonResponse({'success': False, 'message': 'Selected labels not found or already updated.'}, status=404)

            return JsonResponse({'success': True, 'message': f'Successfully updated {updated_count} labels to Printed status.'})

        except Exception as e:
            return JsonResponse({'success': False, 'message': f'An error occurred: {str(e)}'}, status=500)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)

@csrf_exempt
def search_barcode_api(request):
# ... (original search_barcode_api logic remains unchanged) ...
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            barcode_values = data.get('barcodes')

            if not barcode_values or not isinstance(barcode_values, list):
                return JsonResponse({'success': False, 'message': 'Invalid or missing barcode values.'}, status=400)
            
            scanned_barcodes = ScannedBarcode.objects.filter(barcode_value__in=barcode_values)

            labels = ShippingLabelData.objects.filter(
                barcodes__in=scanned_barcodes
            ).distinct().select_related('user', 'location').prefetch_related(
                Prefetch('barcodes', queryset=ScannedBarcode.objects.filter(barcode_value__in=barcode_values))
            )
            
            labels_data = []
            for label in labels:
                labels_data.append({
                    'id': label.id,
                    'file_name': label.path.name,
                    'user': label.user.name if label.user else None,
                    'location_name': label.location.name if label.location else None,
                    'status': label.status,
                    'print_download_status': label.print_download_status,
                    'barcodes': [b.barcode_value for b in label.barcodes.all()]
                })

            if labels_data:
                return JsonResponse({'success': True, 'labels': labels_data})
            else:
                return JsonResponse({'success': False, 'message': 'No matching labels found.'})

        except Exception as e:
            return JsonResponse({'success': False, 'message': f'An error occurred: {str(e)}'}, status=500)
    
    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)

def search_exceptions(request):
# ... (original search_exceptions logic remains unchanged) ...
    if request.method == 'POST':
        try:
            user_location_id = request.user.location_id
            
            # If the user has no location assigned, return an error
            if not user_location_id:
                return JsonResponse({'success': False, 'message': 'User has no location so kindly assign the location.'}, status=403)
            
            data = json.loads(request.body)
            from_date_str = data.get('from_date')
            to_date_str = data.get('to_date')

            if not from_date_str or not to_date_str:
                return JsonResponse({'success': False, 'message': 'Both from_date and to_date are required.'}, status=400)

            from_date = datetime.strptime(from_date_str, '%Y-%m-%d')
            to_date = datetime.strptime(to_date_str, '%Y-%m-%d')
            
            to_date_end = to_date.replace(hour=23, minute=59, second=59, microsecond=999999)

            exceptions: QuerySet = DuplicateBarcodeException.objects.filter(
                upload_date__range=[from_date, to_date_end],
                location_id=user_location_id # Filter by the creator's location
            ).order_by('-upload_date')

            results = []
            for exc in exceptions:
                results.append({
                    'id': exc.id,
                    'file_name': exc.file_name,
                    'duplicate_barcode': exc.duplicate_barcode,
                    'upload_date': exc.upload_date.strftime('%Y-%m-%d %H:%M:%S'),
                    'exception_status': str(exc.exception_status)
                })

            if results:
                return JsonResponse({'success': True, 'exceptions': results})
            else:
                return JsonResponse({'success': True, 'exceptions': [], 'message': 'No exceptions found for this date range.'})

        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'message': 'Invalid JSON in request body.'}, status=400)
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)}, status=500)

    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)

from django.db import transaction
from django.utils import timezone
from django.http import JsonResponse
import json

def clear_exception_barcode(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body)
            exception_id = data.get('exception_id')
            manual_barcode = data.get('barcode_value')

            if not manual_barcode:
                return JsonResponse({'success': False, 'message': 'Barcode value is required.'})

            with transaction.atomic():
                # 1. Retrieve the Exception Record
                exc = DuplicateBarcodeException.objects.select_for_update().get(id=exception_id)
                
                # 2. Insert into ShippingLabelData
                # We use the path stored in exc.file_name and other related fields
                shipping_label = ShippingLabelData.objects.create(
                    path=exc.file_name,            # Path from exception table
                    location_id=exc.location_id,   # Location from exception table
                    user_id=exc.created_by_id,     # Assigning to the creator
                    created_by_id=request.user.id,
                    status=1,                      # Default active status
                    print_download_status=0,
                    updated_by=request.user.id,
                    upload_date=timezone.now(),
                    created_at=timezone.now(),
                    updated_at=timezone.now()
                )

                # 3. Insert into ScannedBarcode
                # Using the newly created shipping_label.id
                ScannedBarcode.objects.create(
                    barcode_value=manual_barcode,
                    shipping_label_id=shipping_label.id,
                    created_by_id=exc.created_by_id,
                    scanned_at=timezone.now(),
                    created_at=timezone.now()
                )

                # 4. Delete from DuplicateBarcodeException
                exc.delete()

            return JsonResponse({'success': True, 'message': 'Record processed and moved successfully.'})

        except DuplicateBarcodeException.DoesNotExist:
            return JsonResponse({'success': False, 'message': 'Exception record not found.'})
        except Exception as e:
            return JsonResponse({'success': False, 'message': str(e)})

    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=405)
def get_shipping_label(request, label_id):
    label = get_object_or_404(ShippingLabelData, pk=label_id)
    file_path = label.path.path
    
    if not file_path:
        raise Http404("File not found.")
        
    try:
        return FileResponse(open(file_path, 'rb'), content_type='application/pdf')
    except FileNotFoundError:
        raise Http404("File not found.")