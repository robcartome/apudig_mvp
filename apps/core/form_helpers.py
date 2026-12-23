from django import forms


def restore_product_initial(form):
    """Restore display metadata for a product submitted in a bound line form."""
    if not form.is_bound:
        return
    try:
        product = form.fields['product'].clean(form.data.get(form.add_prefix('product')))
    except forms.ValidationError:
        return
    if not product:
        return
    unit_id = form.data.get(form.add_prefix('unit')) or str(product.unit_id or '')
    form.initial.update({
        'product': product.pk, 'product_name': product.name, 'product_sku': product.sku,
        'product_unit_id': unit_id, 'product_unit': product.unit.code if product.unit else '',
        'base_unit_id': product.unit_id, 'base_unit_code': product.unit.code if product.unit else '',
        'product_units': product.unit_conversions.filter(active=True).select_related('unit'),
    })
