from django.urls import path

from . import views

app_name = 'whirly'

urlpatterns = [
    path('', views.board, name='board'),
    path('shows/new/', views.show_add, name='show_add'),
    path('shows/<int:pk>/', views.show, name='show'),
    path('contacts/', views.contacts, name='contacts'),
    path('import/', views.import_sheet, name='import'),
    path('people/', views.people, name='people'),
    path('scenes/', views.scenes, name='scenes'),
    path('epks/', views.epks, name='epks'),
    path('public/', views.public, name='public'),
]
