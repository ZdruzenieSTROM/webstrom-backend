from django.test import SimpleTestCase
from rest_framework import serializers


class ListValidationCompatibilityTests(SimpleTestCase):
    def test_many_serializer_errors_keep_their_list_format(self):
        class ItemSerializer(serializers.Serializer):
            count = serializers.IntegerField()

        serializer = ItemSerializer(data=[{'count': 'invalid'}, {'count': 1}], many=True)
        self.assertFalse(serializer.is_valid())
        self.assertIsInstance(serializer.errors, list)
        self.assertIn('count', serializer.errors[0])
        self.assertEqual(serializer.errors[1], {})
