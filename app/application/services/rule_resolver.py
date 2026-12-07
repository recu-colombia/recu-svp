from app.application.ports.repositories import RuleRepository
from app.domain.models import RuleMatch


class RuleResolver:
    """Resuelve reglas con el embudo de especificidad del clasificador (sin prioridad)."""

    def __init__(self, rule_repository: RuleRepository) -> None:
        self._rule_repository = rule_repository

    def resolve(
        self,
        *,
        tipo_documento_id: int | None,
        verbo_id: int | None,
        complemento_directo_id: int | None,
    ) -> list[RuleMatch]:
        reglas = self._rule_repository.find_applicable_rules(
            tipo_documento_id=tipo_documento_id,
            verbo_id=verbo_id,
            complemento_directo_id=complemento_directo_id,
        )
        return self._embudo_reglas(reglas)

    @staticmethod
    def _clave_disparador(regla: RuleMatch) -> tuple[int | None, int | None, int | None]:
        return (
            regla.id_disparador_tipo_documento,
            regla.id_disparador_verbo,
            regla.id_disparador_complemento_directo,
        )

    @classmethod
    def _regla_domina(cls, a: RuleMatch, b: RuleMatch) -> bool:
        """True si a es estrictamente más específica que b."""
        if a.rule_id == b.rule_id:
            return False
        extra = False
        for av, bv in (
            (a.id_disparador_tipo_documento, b.id_disparador_tipo_documento),
            (a.id_disparador_verbo, b.id_disparador_verbo),
            (a.id_disparador_complemento_directo, b.id_disparador_complemento_directo),
        ):
            if bv is not None:
                if av != bv:
                    return False
            elif av is not None:
                extra = True
        return extra

    @classmethod
    def _embudo_reglas(cls, reglas: list[RuleMatch]) -> list[RuleMatch]:
        if not reglas:
            return []
        vigentes = [
            r for r in reglas if not any(cls._regla_domina(otra, r) for otra in reglas)
        ]
        por_disp: dict[tuple[int | None, int | None, int | None], RuleMatch] = {}
        for r in vigentes:
            k = cls._clave_disparador(r)
            if k not in por_disp or int(r.rule_id) < int(por_disp[k].rule_id):
                por_disp[k] = r
        vigentes = list(por_disp.values())

        def spec(r: RuleMatch) -> int:
            return sum(1 for x in cls._clave_disparador(r) if x is not None)

        mejor = max(spec(r) for r in vigentes)
        vigentes = [r for r in vigentes if spec(r) == mejor]
        vigentes.sort(
            key=lambda r: (
                r.id_disparador_complemento_directo is not None,
                r.id_disparador_verbo is not None,
                r.id_disparador_tipo_documento is not None,
                -int(r.rule_id),
            ),
            reverse=True,
        )
        return vigentes[:1]
