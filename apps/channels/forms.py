
"""Forms for class channel creation."""

from django import forms

from apps.servers.subject_codes import (
    SubjectCodeError,
    canonicalize_subject_code,
)


class SubjectChannelForm(forms.Form):
    """Collect subject channel details and professor contact information."""

    subject_code = forms.CharField(
        label="Subject code",
        strip=False,
        help_text="Enter the official subject code from the Certificate of Registration.",
    )
    name = forms.CharField(
        label="Subject name",
        max_length=100,
        strip=True,
    )
    professor_name = forms.CharField(
        label="Professor name",
        max_length=255,
        required=False,
        strip=True,
    )
    professor_email = forms.EmailField(
        label="Professor official email",
        max_length=254,
        required=False,
    )
    office_hours = forms.CharField(
        label="Office hours",
        max_length=255,
        required=False,
        strip=True,
        widget=forms.TextInput(
            attrs={"placeholder": "Example: Monday, 1:00 PM - 3:00 PM"}
        ),
    )

    def clean_subject_code(self):
        raw_code = self.cleaned_data.get("subject_code", "")
        try:
            return canonicalize_subject_code(raw_code)
        except SubjectCodeError as exc:
            raise forms.ValidationError(str(exc)) from None


class ForumChannelForm(forms.Form):
    """Collect a generic forum channel name and slug."""

    name = forms.CharField(
        label="Channel name",
        max_length=100,
        strip=True,
    )
    slug = forms.SlugField(
        label="Channel slug",
        max_length=64,
        allow_unicode=False,
    )

    def clean_slug(self):
        return self.cleaned_data["slug"].lower()


class ForumChannelEditForm(ForumChannelForm):
    """Edit a generic forum channel with optimistic concurrency."""

    edit_version = forms.IntegerField(
        min_value=1,
        widget=forms.HiddenInput,
    )


class SubjectChannelEditForm(forms.Form):
    """Edit subject channel details and professor contact information."""

    edit_version = forms.IntegerField(
        min_value=1,
        widget=forms.HiddenInput,
    )
    name = forms.CharField(
        label="Subject name",
        max_length=100,
        strip=True,
    )
    professor_name = forms.CharField(
        label="Professor name",
        max_length=255,
        required=False,
        strip=True,
    )
    professor_email = forms.EmailField(
        label="Professor official email",
        max_length=254,
        required=False,
    )
    office_hours = forms.CharField(
        label="Consultation information",
        max_length=255,
        required=False,
        strip=True,
    )
