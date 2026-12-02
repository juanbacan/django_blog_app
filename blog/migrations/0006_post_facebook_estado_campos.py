from django.db import migrations, models


def sync_facebook_estado(apps, schema_editor):
    Post = apps.get_model('blog', 'Post')
    Post.objects.filter(publicado_facebook=True).update(facebook_estado='publico')


class Migration(migrations.Migration):

    dependencies = [
        ('blog', '0005_imagenpost_alt'),
    ]

    operations = [
        migrations.AddField(
            model_name='post',
            name='facebook_estado',
            field=models.CharField(
                choices=[
                    ('no_publicado', 'No publicado'),
                    ('draft', 'Borrador en Facebook'),
                    ('publico', 'Público en Facebook'),
                    ('error', 'Error'),
                ],
                default='no_publicado',
                max_length=20,
                verbose_name='Estado Facebook',
            ),
        ),
        migrations.AddField(
            model_name='post',
            name='facebook_post_id',
            field=models.CharField(
                blank=True,
                max_length=100,
                null=True,
                verbose_name='ID del post en Facebook',
            ),
        ),
        migrations.AddField(
            model_name='post',
            name='facebook_titulo_usado',
            field=models.TextField(blank=True, null=True, verbose_name='Título usado en Facebook'),
        ),
        migrations.AddField(
            model_name='post',
            name='facebook_descripcion_usada',
            field=models.TextField(blank=True, null=True, verbose_name='Descripción usada en Facebook'),
        ),
        migrations.AddField(
            model_name='post',
            name='facebook_comentario_usado',
            field=models.TextField(blank=True, null=True, verbose_name='Primer comentario usado en Facebook'),
        ),
        migrations.RunPython(sync_facebook_estado, migrations.RunPython.noop),
    ]
