from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from .models import AccessRole,Pagelist,Assignrole
from django.http import JsonResponse
from django import forms
from django.db.models import Q
import json
import datetime
from django.db import transaction
from .decorators import  get_user_permissions
# Define the form for server-side validation
class LocationForm(forms.Form):
    accessrole = forms.CharField(required=True, max_length=255)

@login_required(login_url='authentication/login')

def index_and_form_handler(request):
    user = request.user 
    # Correctly passing the page name to match your decorators.py mapping
    user_permissions = get_user_permissions(user,'AssignRole')
    
    if request.method == 'POST':
        # CHECK: Allow submission if user has EITHER insert or update permissions
        if user_permissions['can_insert'] or user_permissions['can_update']:
            try:
                if not request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'success': False, 'message': 'Invalid request method.'}, status=400)

                data = json.loads(request.body)
                access_role_id = data.get('access_role_id')
                assigned_pages = data.get('assigned_pages', [])

                if not access_role_id:
                    return JsonResponse({'success': False, 'errors': {'type': ['Please select an Access Role.']}}, status=400)
                
                access_role = get_object_or_404(AccessRole, pk=access_role_id)

                with transaction.atomic():
                    # This effectively handles "Updates" by refreshing the list
                    Assignrole.objects.filter(role_id=access_role_id).delete()

                    for page_data in assigned_pages:
                        page_id = page_data.get('page_id')
                        view_perm = page_data.get('view', False)
                        insert_perm = page_data.get('insert', False)
                        update_perm = page_data.get('update', False)
                        delete_perm = page_data.get('delete', False)
                        
                        if any([view_perm, insert_perm, update_perm, delete_perm]):
                            page = Pagelist.objects.get(pk=page_id)
                            Assignrole.objects.create(
                                role_id=access_role,
                                page=page,
                                view=view_perm,
                                insert=insert_perm,
                                update=update_perm,
                                delete=delete_perm,
                                created_by=request.user,
                                updated_by=request.user,
                            )

                return JsonResponse({'success': True, 'message': 'Role assignments saved successfully.'})

            except Exception as e:
                return JsonResponse({'success': False, 'message': str(e)}, status=500)
        else:
            return JsonResponse({'success': False, 'message': 'Permission denied.'}, status=403)

    # GET Request Logic
    if user_permissions['can_view']:
        access = AccessRole.objects.filter(status=1).order_by('-date')
        pagelist = Pagelist.objects.filter(status=1).order_by('id')
        context = {
            'access': access,
            'pagelist': pagelist,
            'permissions': user_permissions,
        }
      
        return render(request, 'assignrole/index.html', context)
    else:      
        return redirect('unautorized')
@login_required
def get_permissions(request, role_id):
    """
    Fetches existing permissions for a given access role.
    This view is called via AJAX when an access role is selected.
    """
    try:
        # Get all existing permissions for the selected role
        permissions = Assignrole.objects.filter(role_id=role_id)
        
        # Prepare data to be sent as JSON
        permissions_data = []
        for perm in permissions:
            permissions_data.append({
                'page_id': perm.page.id,
                'view': perm.view,
                'insert': perm.insert,
                'update': perm.update,
                'delete': perm.delete,
            })
            
        return JsonResponse({'success': True, 'permissions': permissions_data})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)}, status=500)
