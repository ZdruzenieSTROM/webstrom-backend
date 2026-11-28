import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('competition', '0010_semester_is_public'),
        ('personal', '0005_alter_otherschoolrequest_options'),
    ]

    operations = [
        migrations.AlterField(
            model_name='eventregistration',
            name='profile',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                to='personal.profile',
                verbose_name='profil'),
        ),
    ]
