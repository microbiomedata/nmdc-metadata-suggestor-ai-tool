from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from nmdc_metadata_suggestor_ai_tool.models.llm_output import LLMOutput
from nmdc_metadata_suggestor_ai_tool.models.metadata_mapper_output import MetadataMapperOutput

PHAGE_CSV_CONTENT = (
    "specimen_collector_sample_id,bioproject_accession,biosample_accession,"
    "geo_loc_name_country,geo_loc_name_city,organism\n"
    "CAN.22c,PRJEB13831,SAMEA4527610,Canada,Ottawa,wastewater metagenome\n"
)
PHAGE_FILE = {
    "filename": "PRJEB13831_Phage_metadata.csv",
    "content": PHAGE_CSV_CONTENT,
    "file_id": "phage-001",
}
TEST_SUBMISSION = {
    "study_form": {
        "studyName": "Test Soil Study",
        "piEmail": "test.pi@example.org",
        "dataDois": [
            {
                "value": "10.1073/pnas.2004192118",
                "provider": "osti",
            }
        ],
        "publicationDois": [
            {
                "value": "10.1038/s41587-020-0718-6",
                "provider": None,
            }
        ],
        "description": (
            "soil samples with multiple reps for genomics from different crop fields. "
            "corn and soy bean rotation with and without fertilizer"
        ),
    },
    "source_client": "submission_portal",
    "is_test_submission": True,
    "id": "b6a4c55d-cb1e-43e2-87bb-821c7e4e52f9",
    "study_name": "Test Soil Study",
}
TEST_SAMPLE_SET = {
    "id": "0e68747c-cb3f-4f9a-a956-748bc910843d",
    "name": "Sample Set 2",
    "templates": ["host-associated", "emsl", "jgi_mg", "jgi_mg_lr", "jgi_mt"],
    "sample_environment_form": {
        "packageName": ["soil"],
        "validation": [],
    },
    "sample_data": {
        "data": {
            "soil_data": [
                {
                    "elev": 90,
                    "depth": "0 - 0.1",
                    "lat_lon": "12.34 -56.78",
                    "samp_name": "one very good sample",
                    "store_cond": "fresh",
                    "geo_loc_name": "USA: Oregon, Eugene",
                    "growth_facil": "field",
                    "analysis_type": [
                        "metabolomics",
                        "lipidomics",
                        "natural organic matter",
                        "metaproteomics",
                    ],
                    "collection_date": "2024-12-24",
                    "samp_store_temp": -80,
                }
            ]
        }
    },
}


class CsvFile(BaseModel):
    filename: str = Field(
        min_length=1,
        description="Original filename of the uploaded CSV file.",
        examples=[PHAGE_FILE["filename"]],
    )
    content: str = Field(
        min_length=1,
        description="UTF-8 CSV content to upload for metadata mapping.",
        examples=[PHAGE_CSV_CONTENT],
    )
    file_id: str | None = Field(
        default=None,
        description="Optional caller-provided identifier used to reference this file.",
        examples=[PHAGE_FILE["file_id"]],
    )


class MapperRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "files": [PHAGE_FILE],
                "mixs_extensions": ["water"],
            }
        }
    )

    files: list[CsvFile] = Field(
        min_length=1,
        description="CSV files whose columns should be mapped to NMDC metadata slots.",
        examples=[[PHAGE_FILE]],
    )
    mixs_extensions: list[str] = Field(
        min_length=1,
        description="MIxS extension names to use when mapping the uploaded columns.",
        examples=[["water"]],
    )
    session_id: str | None = Field(
        default=None,
        description="Existing agent session identifier to resume, if available.",
        examples=["sess-mapper"],
    )
    timeout_seconds: int | None = Field(
        default=None,
        description="Optional sandbox timeout override in seconds.",
        examples=[300],
    )


class EnvTriadRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "submission_object": TEST_SUBMISSION,
                "sample_set_object": TEST_SAMPLE_SET,
                "interface_names": ["soil"],
                "max_tokens": 4096,
                "chunk_size": 50,
            }
        }
    )

    submission_object: dict[str, Any] = Field(
        description="Raw NMDC submission object containing study metadata.",
        examples=[TEST_SUBMISSION],
    )
    sample_set_object: dict[str, Any] = Field(
        description="Raw NMDC sample-set object containing the sample_data records.",
        examples=[TEST_SAMPLE_SET],
    )
    interface_names: list[str] = Field(
        min_length=1,
        description="MIxS extension names for the samples.",
        examples=[["soil"]],
    )
    max_tokens: int | None = Field(
        default=None,
        gt=0,
        description="Optional maximum number of tokens in each model response.",
        examples=[4096],
    )
    chunk_size: int = Field(
        default=50,
        gt=0,
        description="Number of extracted samples to process in each recommendation chunk.",
        examples=[50],
    )
    session_id: str | None = Field(
        default=None,
        description="Existing agent session identifier to resume, if available.",
        examples=["sess-agentic"],
    )
    timeout_seconds: int | None = Field(
        default=None,
        description="Optional sandbox timeout override in seconds.",
        examples=[300],
    )


class MetadataSuggestRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "submission": TEST_SUBMISSION,
                "sample_set": TEST_SAMPLE_SET,
                "interface_names": ["soil"],
            }
        }
    )

    submission: dict[str, Any] = Field(
        description="NMDC submission object containing study and submission metadata.",
        examples=[TEST_SUBMISSION],
    )
    sample_set: dict[str, Any] | None = Field(
        default=None,
        description="Optional sample-set object containing templates and sample data.",
        examples=[TEST_SAMPLE_SET],
    )
    interface_names: list[str] | None = Field(
        default=None,
        description="Optional MIxS extension names to scope the suggestions.",
        examples=[["soil"]],
    )
    session_id: str | None = Field(
        default=None,
        description="Existing agent session identifier to resume, if available.",
        examples=["sess-agentic"],
    )
    timeout_seconds: int | None = Field(
        default=None,
        description="Optional sandbox timeout override in seconds.",
        examples=[300],
    )


class RecommendationRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "submission_object": TEST_SUBMISSION,
                "sample_set_object": TEST_SAMPLE_SET,
                "interface_name": "soil",
                "max_tokens": 4096,
            }
        }
    )

    submission_object: dict[str, Any] = Field(
        description="Raw NMDC submission object containing study metadata.",
        examples=[TEST_SUBMISSION],
    )
    sample_set_object: dict[str, Any] = Field(
        description="Raw NMDC sample-set object used to build submission context.",
        examples=[TEST_SAMPLE_SET],
    )
    interface_name: str | None = Field(
        default=None,
        description="Optional MIxS interface value or interface class name to scope context.",
        examples=["soil"],
    )
    max_tokens: int | None = Field(
        default=None,
        gt=0,
        description="Optional maximum number of tokens in the model response.",
        examples=[4096],
    )
    timeout_seconds: int | None = Field(
        default=None,
        description="Optional sandbox timeout override in seconds.",
        examples=[300],
    )


class MapperResponse(BaseModel):
    sandbox_id: str = Field(
        description="Identifier of the E2B sandbox used for the completed run.",
        examples=["sbx-12345678"],
    )
    session_id: str | None = Field(
        default=None,
        description="Agent session identifier returned when the pipeline can be resumed.",
        examples=["sess-mapper"],
    )
    duration_seconds: float = Field(
        description="Total pipeline execution time in seconds.",
        examples=[5.0],
    )
    output: MetadataMapperOutput = Field(
        description="Suggested source-file and column mappings produced by the mapper."
    )


class SuggestResponse(BaseModel):
    sandbox_id: str = Field(
        description="Identifier of the E2B sandbox used for the completed run.",
        examples=["sbx-12345678"],
    )
    session_id: str | None = Field(
        default=None,
        description="Agent session identifier returned when the pipeline can be resumed.",
        examples=["sess-agentic"],
    )
    duration_seconds: float = Field(
        description="Total pipeline execution time in seconds.",
        examples=[8.0],
    )
    output: LLMOutput = Field(
        description="Validated metadata field recommendations produced by the agent."
    )
