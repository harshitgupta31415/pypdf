"""Tests for removing annotations without changing order or error behaviour."""

from io import BytesIO
from types import MethodType

import pytest

from pypdf import ObjectDeletionFlag, PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NullObject,
    PdfObject,
    RectangleObject,
    TextStringObject,
)


def make_annotations(count, storage="indirect"):
    writer = PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    annotations = ArrayObject()
    for index in range(count):
        annotation = DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Link" if index % 2 == 0 else "/Text"),
            NameObject("/Rect"): RectangleObject((10, 10, 50, 30)),
            NameObject("/NM"): TextStringObject(f"employee-note-{index}"),
        })
        annotations.append(annotation if storage == "direct" else writer._add_object(annotation))
    page[NameObject("/Annots")] = writer._add_object(annotations) if storage == "array-reference" else annotations
    return writer, page, annotations


@pytest.mark.parametrize("count", [0, 1, 2, 32, 33, 64, 256])
@pytest.mark.parametrize("storage", ["direct", "indirect", "array-reference"])
@pytest.mark.parametrize("action", ["all", "links", "objects", "selected"])
def test_annotation_removal(count, storage, action):
    writer, page, annotations = make_annotations(count, storage)
    references = [an for an in annotations if isinstance(an, IndirectObject)]
    removed = references if action != "selected" else references[::2]

    if action == "links":
        writer.remove_links()
    elif action == "objects":
        writer.remove_objects_from_page(page, ObjectDeletionFlag.ALL_ANNOTATIONS)
    else:
        writer.remove_annotations(("/Link",) if action == "selected" else None)

    assert page["/Annots"] is annotations
    expected = [f"employee-note-{i}" for i in range(1, count, 2)] if action == "selected" else []
    assert [an.get_object()["/NM"] for an in annotations] == expected
    assert all(isinstance(writer._objects[an.idnum - 1], NullObject) for an in removed)
    stream = BytesIO()
    writer.write(stream)
    reader = PdfReader(stream)
    assert len(reader.pages[0]["/Annots"]) == len(expected)


@pytest.mark.parametrize("position", [0, 1, 32, 63])
def test_annotation_removal_keeps_partial_changes_on_error(position):
    writer, page, annotations = make_annotations(64)
    bad_reference = IndirectObject(len(writer._objects) + 100, 0, writer)
    annotations.insert(position, bad_reference)
    original = annotations[:]
    with pytest.raises(IndexError, match="list index out of range"):
        writer.remove_annotations(None)
    assert page["/Annots"] is annotations
    assert annotations == original[position:]
    assert all(isinstance(writer._objects[an.idnum - 1], NullObject) for an in original[:position])
    assert all(not isinstance(writer._objects[an.idnum - 1], NullObject) for an in original[position + 1:])


def test_annotation_removal_duplicate_references():
    writer, page, annotations = make_annotations(64)
    references = annotations[:]
    annotations.extend(references[:4])
    writer.remove_annotations(None)
    assert page["/Annots"] is annotations
    assert annotations == []
    assert all(isinstance(writer._objects[an.idnum - 1], NullObject) for an in references)


@pytest.mark.parametrize("storage", ["direct", "indirect"])
@pytest.mark.parametrize("selected", [False, True])
def test_annotation_removal_incremental_writer(storage, selected):
    original, _, _ = make_annotations(64, storage)
    source = BytesIO()
    original.write(source)
    writer = PdfWriter(source, incremental=True)
    annotations = writer.pages[0]["/Annots"]
    writer.remove_annotations("/Link" if selected else None)
    assert writer.pages[0]["/Annots"] is annotations
    expected = [f"employee-note-{i}" for i in range(1, 64, 2)] if selected else []
    assert [an.get_object()["/NM"] for an in annotations] == expected
    if storage == "direct":
        output = BytesIO()
        writer.write(output)
        assert len(PdfReader(output).pages[0]["/Annots"]) == len(expected)


def test_annotation_removal_custom_selector():
    writer, _, annotations = make_annotations(64)
    lengths = []

    class Selector:
        def __contains__(self, subtype) -> bool:
            lengths.append(len(annotations))
            return subtype == "/Link"

    writer.remove_annotations(Selector())
    assert lengths == [64 - (i + 1) // 2 for i in range(64)]
    assert [an.get_object()["/NM"] for an in annotations] == [f"employee-note-{i}" for i in range(1, 64, 2)]


def test_annotation_removal_generator_selector():
    writer, _, annotations = make_annotations(64)
    writer.remove_annotations(subtype for subtype in ("/Link", "/Text"))
    assert [an.get_object()["/NM"] for an in annotations] == [f"employee-note-{i}" for i in range(2, 64)]


def test_annotation_removal_custom_array():
    writer, page, original = make_annotations(64)
    lengths = []

    class ObservedArray(ArrayObject):
        def __delitem__(self, index) -> None:
            lengths.append(len(self))
            super().__delitem__(index)

    annotations = ObservedArray(original)
    page[NameObject("/Annots")] = annotations
    writer.remove_annotations(None)
    assert lengths == list(range(64, 0, -1))
    assert annotations == []


def test_annotation_removal_custom_array_resolver():
    writer, _, annotations = make_annotations(64)
    lengths = []

    def resolve() -> ArrayObject:
        lengths.append(len(annotations))
        return annotations

    annotations.get_object = resolve
    writer.remove_annotations(None)
    assert lengths == [size for size in range(64, 0, -1) for _ in range(3)] + [0]
    assert annotations == []


def test_annotation_removal_rebound_array_resolver():
    writer, page, annotations = make_annotations(64, "direct")
    other = ArrayObject(annotations)
    annotations.get_object = MethodType(PdfObject.get_object, other)
    writer.remove_annotations(None)
    assert page.raw_get("/Annots") is annotations
    assert len(annotations) == 64
    assert other == []


def test_annotation_removal_custom_annotation_resolver():
    writer, page, annotations = make_annotations(64, "direct")
    lengths = []

    def resolve() -> DictionaryObject:
        lengths.append(len(annotations))
        return special

    special = annotations[32]
    special.get_object = resolve
    writer.remove_annotations(None)
    assert lengths == [32]
    assert page["/Annots"] is annotations
    assert annotations == []


def test_annotation_removal_custom_writer_resolver():
    writer, _, annotations = make_annotations(64)
    references = {an.idnum for an in annotations}
    lengths = []
    original = writer.get_object

    def resolve(reference) -> PdfObject:
        if isinstance(reference, IndirectObject) and reference.idnum in references:
            lengths.append(len(annotations))
        return original(reference)

    writer.get_object = resolve
    writer.remove_annotations(None)
    assert lengths == list(range(64, 0, -1))
    assert annotations == []


def test_annotation_removal_self_referencing_indirect_array():
    writer, page, annotations = make_annotations(64, "array-reference")
    array_reference = page.raw_get("/Annots")
    annotations.insert(32, array_reference)
    original = annotations[:]
    with pytest.raises(TypeError, match="support item deletion"):
        writer.remove_annotations(None)
    assert annotations == original[32:]
    assert isinstance(writer._objects[array_reference.idnum - 1], NullObject)
