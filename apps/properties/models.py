from django.db import models

from apps.common.models import TimeStampedModel


class PropertyGroup(TimeStampedModel):
    """
    A portfolio grouping (e.g. "Al Hilal", "Zeredia Luxury Stays"). Modeled
    as real data rather than a hardcoded choices list, so new portfolios can
    be added by a super_admin without a code change or migration.
    """

    name = models.CharField(max_length=120, unique=True)
    code = models.SlugField(max_length=20, unique=True, help_text="Short code, e.g. 'AH', 'Z'.")
    color_hex = models.CharField(
        max_length=7, blank=True, help_text="Optional accent color for the frontend, e.g. #C9A07A."
    )

    class Meta:
        db_table = "properties_group"
        ordering = ["name"]
        verbose_name = "Property Group"

    def __str__(self):
        return self.name


class PropertyType(TimeStampedModel):
    """
    A property category (e.g. "Residential", "Luxury Stays"). Modeled as
    real data - listable and creatable via the API - rather than a
    hardcoded dropdown in the frontend, so a super_admin can add a new
    type at any time with no code change on either side.
    """

    name = models.CharField(max_length=100, unique=True)

    class Meta:
        db_table = "properties_type"
        ordering = ["name"]
        verbose_name = "Property Type"

    def __str__(self):
        return self.name


class Property(TimeStampedModel):
    """A single physical building/complex managed on the platform."""

    name = models.CharField(max_length=150, unique=True)
    group = models.ForeignKey(
        PropertyGroup, on_delete=models.SET_NULL, null=True, blank=True, related_name="properties"
    )
    property_type = models.ForeignKey(
        PropertyType,
        on_delete=models.PROTECT,
        related_name="properties",
        help_text="e.g. 'Residential', 'Luxury Stays' - selected from PropertyType, not free text.",
    )
    address = models.TextField(blank=True)
    city = models.CharField(max_length=100, blank=True)
    country = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)

    class Meta:
        db_table = "properties_property"
        ordering = ["name"]
        verbose_name_plural = "Properties"

    def __str__(self):
        return self.name
