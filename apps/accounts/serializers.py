from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from apps.properties.serializers import PropertyLiteSerializer

from .models import User


class ZerediaTokenObtainPairSerializer(TokenObtainPairSerializer):
    """
    Standard SimpleJWT login (username + password) but the returned tokens
    also carry role/property claims, and the response body includes the
    full user profile so the frontend doesn't need a second round trip
    right after login.
    """

    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["role"] = user.role
        token["property_id"] = str(user.property_id) if user.property_id else None
        token["full_name"] = user.get_full_name() or user.username
        return token

    def validate(self, attrs):
        data = super().validate(attrs)
        data["user"] = UserSerializer(self.user).data
        return data


class UserSerializer(serializers.ModelSerializer):
    property = PropertyLiteSerializer(read_only=True)
    full_name = serializers.SerializerMethodField()
    permissions = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "full_name",
            "email",
            "phone",
            "role",
            "property",
            "permissions",
            "is_active",
            "date_joined",
            "last_login",
        ]
        read_only_fields = fields

    def get_full_name(self, obj):
        return obj.get_full_name() or obj.username

    def get_permissions(self, obj):
        # Designation-based permission codes (super_admin gets all of them).
        from apps.common.rbac import ALL_CODES, user_codes

        granted = user_codes(obj)
        return [c for c in ALL_CODES if c in granted]


class UserWriteSerializer(serializers.ModelSerializer):
    """Used by super_admin to create/update staff & admin accounts."""

    password = serializers.CharField(write_only=True, required=False, min_length=8)

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "password",
            "email",
            "first_name",
            "last_name",
            "phone",
            "role",
            "property",
            "is_active",
        ]

    def validate(self, attrs):
        role = attrs.get("role", getattr(self.instance, "role", None))
        property_ = attrs.get("property", getattr(self.instance, "property", None))
        if role == User.Roles.STAFF and property_ is None:
            raise serializers.ValidationError({"property": "Staff users must be assigned a property."})
        if role == User.Roles.SUPER_ADMIN and property_ is not None:
            raise serializers.ValidationError({"property": "Super admins must not be tied to a single property."})

        # `password` is optional on the field itself so PATCH-style partial
        # updates can omit it - but it's mandatory the first time a user is
        # created, since there'd otherwise be no way to log in.
        if self.instance is None and not attrs.get("password"):
            raise serializers.ValidationError({"password": "This field is required when creating a user."})

        return attrs

    def create(self, validated_data):
        # Safe now: validate() guarantees "password" is present on create.
        password = validated_data.pop("password")
        user = User(**validated_data)
        user.set_password(password)
        user.full_clean()
        user.save()
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.full_clean()
        instance.save()
        return instance
