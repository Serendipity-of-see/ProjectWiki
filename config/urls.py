from django.contrib import admin
from django.contrib.auth import views as auth
from django.urls import path

from wiki import (
    api,
    artifact_views,
    basic,
    child_views,
    core_views,
    import_views,
    preferences,
    profile_views,
    relation_views,
    research_views,
    views,
)
from wiki.discovery import selection

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", views.explore, name="explore"),
    path("research/", research_views.research, name="research"),
    path("api/v1/research", research_views.research_api, name="research_api"),
    path("plugins/", profile_views.plugins, name="plugins"),
    path("plugins/children/", child_views.save, name="child_settings"),
    path("imports/", import_views.index, name="imports"),
    path("imports/sources/", import_views.sources, name="sources"),
    path("plugins/profiles/", profile_views.manage, name="profiles"),
    path("plugins/discovery/", selection.save, name="discovery_preferences"),
    path("entries/", basic.index, name="entries"),
    path("entries/new/", core_views.compose, name="entry_new"),
    path("entries/<uuid:object_id>/edit/", core_views.compose, name="entry_edit"),
    path("entries/export/", basic.export, name="export_entries"),
    path("preferences/", preferences.update, name="preferences"),
    path("login/", auth.LoginView.as_view(template_name="wiki/login.html"), name="login"),
    path("logout/", auth.LogoutView.as_view(), name="logout"),
    path("software/<slug:slug>/", views.detail, name="detail"),
    path("software/<slug:slug>/results/", artifact_views.results, name="artifact_results"),
    path("relations/<uuid:relation_id>/", relation_views.history, name="relation_history"),
    path("software/<slug:slug>/new/<slug:kind>/", views.compose, name="compose"),
    path("software/<slug:slug>/edit/<slug:kind>/<uuid:object_id>/", views.compose, name="edit"),
    path("entries/<uuid:object_id>/", views.record, name="record"),
    path("me/", core_views.mine, name="mine"),
    path("review/", core_views.queue, name="queue"),
    path("review/<int:revision_id>/", core_views.decide, name="decide"),
    path("api/v1/software/<slug:slug>/results", api.results, name="api_results"),
    path("api/v1/relations/<uuid:relation_id>", api.relation, name="api_relation"),
    path("api/v1/search", api.search),
    path("api/v1/objects/<uuid:object_id>", api.item),
    path("api/v1/contributions", api.contribute),
    path("api/v1/contributions/<uuid:request_id>", api.receipt),
]
