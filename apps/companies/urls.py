from django.urls import path

from .views import branding_logo, company_group_workspace, select_company, select_company_group

urlpatterns = [
    path("select/", select_company, name="select_company"),
    path("groups/", company_group_workspace, name="company_group_workspace"),
    path("groups/<uuid:pk>/select/", select_company_group, name="select_company_group"),
    path("<uuid:pk>/branding/logo/", branding_logo, name="company_branding_logo"),
]
