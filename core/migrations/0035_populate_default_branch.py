# Generated data migration for Multi-Branch (Asosiy filial - Olmazor)

from django.db import migrations


def populate_default_branch(apps, schema_editor):
    Branch = apps.get_model('core', 'Branch')
    CustomUser = apps.get_model('core', 'CustomUser')
    Teacher = apps.get_model('core', 'Teacher')
    Manager = apps.get_model('core', 'Manager')
    Group = apps.get_model('core', 'Group')
    Student = apps.get_model('core', 'Student')
    DeletedStudent = apps.get_model('core', 'DeletedStudent')
    TemporaryStudent = apps.get_model('core', 'TemporaryStudent')
    MonthlyPayment = apps.get_model('core', 'MonthlyPayment')
    PaymentRequest = apps.get_model('core', 'PaymentRequest')
    AuditLog = apps.get_model('core', 'AuditLog')

    main_branch, _ = Branch.objects.get_or_create(
        code='main',
        defaults={
            'name': "Asosiy filial (Olmazor)",
            'address': "Toshkent sh., Olmazor tumani",
            'phone': "",
            'is_active': True,
        },
    )

    # Barcha mavjud ma'lumotlarni Asosiy filialga biriktirish (hech narsa branch=None bo'lib qolmasin)
    Group.objects.filter(branch__isnull=True).update(branch=main_branch)
    Teacher.objects.filter(branch__isnull=True).update(branch=main_branch)
    Manager.objects.filter(branch__isnull=True).update(branch=main_branch)
    CustomUser.objects.filter(
        role__in=('teacher', 'manager'),
        is_superuser=False,
        branch__isnull=True,
    ).update(branch=main_branch)

    # Faol hamda soft-delete/arxivdagi barcha o'quvchilar
    Student._base_manager.filter(branch__isnull=True).update(branch=main_branch)
    DeletedStudent.objects.filter(branch__isnull=True).update(branch=main_branch)
    TemporaryStudent.objects.filter(branch__isnull=True).update(branch=main_branch)
    MonthlyPayment.objects.filter(branch__isnull=True).update(branch=main_branch)
    PaymentRequest.objects.filter(branch__isnull=True).update(branch=main_branch)
    AuditLog.objects.filter(branch__isnull=True).update(branch=main_branch)


def reverse_populate_default_branch(apps, schema_editor):
    # Orqaga qaytarishda mavjud ma'lumotlarni o'chirmaymiz
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0034_add_branch_multitenancy'),
    ]

    operations = [
        migrations.RunPython(populate_default_branch, reverse_populate_default_branch),
    ]
