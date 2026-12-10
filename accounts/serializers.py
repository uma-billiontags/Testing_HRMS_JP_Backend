# accounts/serializers.py

from rest_framework import serializers
from .models import Admin, Employee


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, style={"input_type": "password"})

    def validate(self, attrs):
        email = attrs["email"]
        password = attrs["password"]

        # Check Admin table first, then Employee table.
        admin = Admin.objects.filter(email=email).first()
        if admin and admin.check_password(password):
            attrs["principal"] = admin
            attrs["role"] = "admin"
            return attrs

        employee = Employee.objects.filter(email=email).first()
        if employee and employee.check_password(password):
            attrs["principal"] = employee
            attrs["role"] = "employee"
            return attrs

        raise serializers.ValidationError("Invalid email or password")


class AdminSerializer(serializers.ModelSerializer):
    class Meta:
        model = Admin
        fields = ["id", "name", "email"]


class EmployeeSerializer(serializers.ModelSerializer):
    belong_to_admin_name = serializers.CharField(source="belong_to_admin.name", read_only=True, default=None)
    belong_to_admin_email = serializers.CharField(source="belong_to_admin.email", read_only=True, default=None)
    belong_to_tl_name = serializers.CharField(source="belong_to_tl.name", read_only=True, default=None)

    class Meta:
        model = Employee
        fields = [
            "id", "name", "email", "department", "role", "team_lead_slot",
            "belong_to_admin", "belong_to_admin_name", "belong_to_admin_email",
            "belong_to_tl", "belong_to_tl_name"
        ]
        

class EmployeeCredentialSerializer(serializers.ModelSerializer):
    """Used by the Team Access list/table — includes the password for viewing."""
    belong_to_admin_name = serializers.CharField(source="belong_to_admin.name", read_only=True, default=None)
    belong_to_admin_email = serializers.CharField(source="belong_to_admin.email", read_only=True, default=None)
    belong_to_tl_name = serializers.CharField(source="belong_to_tl.name", read_only=True, default=None)

    class Meta:
        model = Employee
        fields = [
            "id", "employee_id", "name", "email", "password", "department",
            "role", "team_lead_slot", "belong_to_admin", "belong_to_admin_name", "belong_to_admin_email",
            "belong_to_tl", "belong_to_tl_name", "is_active", "created_at"
        ]


class EmployeeWriteSerializer(serializers.ModelSerializer):
    password = serializers.CharField(required=False, allow_blank=True)
    belong_to_admin = serializers.PrimaryKeyRelatedField(
        queryset=Admin.objects.all(), required=False, allow_null=True
    )
    belong_to_tl = serializers.PrimaryKeyRelatedField(
        queryset=Employee.objects.all(), required=False, allow_null=True
    )

    class Meta:
        model = Employee
        fields = [
            "id", "employee_id", "name", "email", "password",
            "department", "role", "team_lead_slot", "belong_to_admin", "belong_to_tl", "is_active"
        ]
        extra_kwargs = {
            "name": {"required": True},
            "email": {"required": True},
            "is_active": {"required": False},
        }

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name cannot be blank.")
        return value

    def validate_employee_id(self, value):
        value = value.strip() if value else value
        if not value:
            raise serializers.ValidationError("Employee ID is required.")
        qs = Employee.objects.filter(employee_id__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("An employee with this ID already exists.")
        return value

    def validate_email(self, value):
        qs = Employee.objects.filter(email__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("An employee with this email already exists.")
        # ← NEW — cross-table check
        if Admin.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("This email is already registered as an Admin.")
        return value

    def to_internal_value(self, data):
        data = data.copy() if hasattr(data, "copy") else dict(data)
        return super().to_internal_value(data)

    def validate(self, attrs):
        if self.instance is None and not attrs.get("password"):
            raise serializers.ValidationError({"password": "Password is required when creating a new team member."})

        role = attrs.get("role", getattr(self.instance, "role", ""))
        role_is_tl = role.strip().lower() in {"tl", "team lead"}
        department = attrs.get("department", getattr(self.instance, "department", ""))
        team_lead_slot = attrs.get("team_lead_slot", getattr(self.instance, "team_lead_slot", None))
        reporting_tl = attrs.get("belong_to_tl", getattr(self.instance, "belong_to_tl", None))
        reporting_admin = attrs.get("belong_to_admin", getattr(self.instance, "belong_to_admin", None))

        if role_is_tl and reporting_tl:
            raise serializers.ValidationError({"belong_to_tl": "A Team Lead must report directly to an Admin."})
        if role_is_tl:
            if not department:
                raise serializers.ValidationError({"department": "Select a department for this Team Lead."})
            if team_lead_slot not in (1, 2, 3):
                raise serializers.ValidationError({"team_lead_slot": "Select TL-1, TL-2, or TL-3 for this department."})
            occupied = Employee.objects.filter(
                department__iexact=department,
                team_lead_slot=team_lead_slot,
                role__iregex=r"^(tl|team lead)$",
            )
            if self.instance:
                occupied = occupied.exclude(pk=self.instance.pk)
            if occupied.exists():
                raise serializers.ValidationError({"team_lead_slot": f"TL-{team_lead_slot} is already assigned in this department."})
        else:
            attrs["team_lead_slot"] = None
        if reporting_tl:
            if role_is_tl:
                raise serializers.ValidationError({"belong_to_tl": "A Team Lead cannot report to another Team Lead."})
            if self.instance and reporting_tl.pk == self.instance.pk:
                raise serializers.ValidationError({"belong_to_tl": "A team member cannot report to themselves."})
            if reporting_tl.role.strip().lower() not in {"tl", "team lead"}:
                raise serializers.ValidationError({"belong_to_tl": "Select an employee with the TL role."})
            attrs["belong_to_admin"] = None
        elif reporting_admin:
            attrs["belong_to_tl"] = None
        return attrs
    
    def create(self, validated_data):
        raw_password = validated_data.pop("password")
        employee = Employee(**validated_data)
        employee.set_password(raw_password)
        employee.save()
        return employee

    def update(self, instance, validated_data):
        raw_password = validated_data.pop("password", None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if raw_password:
            instance.set_password(raw_password)
        instance.save()
        return instance
    
# accounts/serializers.py — add these

class AdminCredentialSerializer(serializers.ModelSerializer):
    """Used by the Team Access Admin tab — includes the password for viewing."""
    class Meta:
        model = Admin
        fields = ["id", "name", "email", "password", "is_active", "created_at"]


class AdminWriteSerializer(serializers.ModelSerializer):
    password = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = Admin
        fields = ["id", "name", "email", "password", "is_active"]
        extra_kwargs = {
            "name": {"required": True},
            "email": {"required": True},
            "is_active": {"required": False},
        }

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name cannot be blank.")
        return value

    def validate_email(self, value):
        qs = Admin.objects.filter(email__iexact=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("An admin with this email already exists.")
        # ← NEW — cross-table check
        if Employee.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("This email is already registered as an Employee.")
        return value

    def validate(self, attrs):
        if self.instance is None and not attrs.get("password"):
            raise serializers.ValidationError({"password": "Password is required when creating a new admin."})
        return attrs

    def create(self, validated_data):
        raw_password = validated_data.pop("password")
        admin = Admin(**validated_data)
        admin.set_password(raw_password)
        admin.save()
        return admin

    def update(self, instance, validated_data):
        raw_password = validated_data.pop("password", None)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if raw_password:
            instance.set_password(raw_password)
        instance.save()
        return instance
