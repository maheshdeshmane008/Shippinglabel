from django.urls import path
from . import views

urlpatterns = [
    path('', views.index_and_form_handler, name='dashboard'),
   
   
]