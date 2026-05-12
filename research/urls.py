from django.urls import path

from research import views


urlpatterns = [
    path("", views.APIRootView.as_view(), name="api-root"),
    path("sessions/", views.SessionCreateView.as_view(), name="session-create"),
    path("sessions/<uuid:session_id>/", views.SessionDetailView.as_view(), name="session-detail"),
    path(
        "sessions/<uuid:session_id>/findings/",
        views.SessionFindingsView.as_view(),
        name="session-findings",
    ),
    path("repos/", views.RepositoryListView.as_view(), name="repo-list"),
    path("repos/<uuid:repo_id>/", views.RepositoryDetailView.as_view(), name="repo-detail"),
    path("repos/<uuid:repo_id>/sessions/", views.RepoSessionsView.as_view(), name="repo-sessions"),
]
